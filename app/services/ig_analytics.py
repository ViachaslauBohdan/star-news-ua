from __future__ import annotations

import re
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

import requests
import structlog

from app.config import Settings
from app.constants import DEFAULT_TRACKED_ENTITIES
from app.db import Database
from app.utils.dates import KYIV_TZ
from app.utils.text import normalize_for_match

log = structlog.get_logger()

GRAPH_VERSION = "v21.0"
PERFORMANCE_CONTEXT_KEY = "performance_context"


def _graph_base(token: str) -> str:
    return (
        f"https://graph.facebook.com/{GRAPH_VERSION}"
        if (token or "").startswith("EAA")
        else f"https://graph.instagram.com/{GRAPH_VERSION}"
    )


def _match_entities_in_caption(caption: str) -> list[str]:
    norm = " " + normalize_for_match(caption or "") + " "
    matched: list[str] = []
    for entry in DEFAULT_TRACKED_ENTITIES:
        name = entry["name"]
        aliases = [name, *entry.get("aliases", [])]
        for alias in aliases:
            clean = alias.rstrip("*").strip()
            if len(clean) < 3:
                continue
            a_norm = normalize_for_match(clean)
            if a_norm and f" {a_norm} " in norm:
                matched.append(name)
                break
    return matched[:3]


def _extract_hashtags(caption: str) -> list[str]:
    return [t.casefold() for t in re.findall(r"#[\wіїєґІЇЄҐ]+", caption or "")]


def _engagement_score(post: dict[str, Any]) -> float:
    reach = float(post.get("views") or post.get("reach") or 0)
    likes = float(post.get("likes") or 0)
    comments = float(post.get("comments") or 0)
    saved = float(post.get("saved") or 0)
    shares = float(post.get("shares") or 0)
    return round(reach * 0.05 + likes * 3.0 + comments * 8.0 + saved * 10.0 + shares * 12.0, 2)


def analyze_posts_payload(account: dict[str, Any], raw_posts: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute likes/shares/saves/views breakdown and build feedback context for future posts."""
    enriched: list[dict[str, Any]] = []
    by_entity: dict[str, list[float]] = defaultdict(list)
    by_format: dict[str, list[float]] = defaultdict(list)
    by_tag: dict[str, list[float]] = defaultdict(list)
    by_hour: dict[int, list[float]] = defaultdict(list)

    tot_likes = tot_comments = tot_shares = tot_saved = tot_reach = tot_views = 0

    for raw in raw_posts:
        caption = str(raw.get("caption") or "")
        first_line = next((ln.strip() for ln in caption.splitlines() if ln.strip()), "")[:110]
        fmt = str(raw.get("media_product_type") or raw.get("media_type") or "IMAGE").upper()
        if fmt == "FEED":
            fmt = str(raw.get("media_type") or "IMAGE").upper()
        likes = int(raw.get("like_count") or raw.get("likes") or 0)
        comments = int(raw.get("comments_count") or raw.get("comments") or 0)
        shares = int(raw.get("shares") or 0)
        saved = int(raw.get("saved") or 0)
        reach = int(raw.get("reach") or 0)
        views = int(raw.get("views") or 0)

        tot_likes += likes
        tot_comments += comments
        tot_shares += shares
        tot_saved += saved
        tot_reach += reach
        tot_views += views

        entities = _match_entities_in_caption(caption)
        tags = _extract_hashtags(caption)
        item = {
            "id": str(raw.get("id") or ""),
            "timestamp": str(raw.get("timestamp") or ""),
            "permalink": str(raw.get("permalink") or ""),
            "format": fmt,
            "headline": first_line,
            "likes": likes,
            "comments": comments,
            "shares": shares,
            "saved": saved,
            "reach": reach,
            "views": views,
            "entities": entities,
            "tags": tags[:6],
        }
        score = _engagement_score(item)
        item["viral_score"] = score
        enriched.append(item)

        by_format[fmt].append(score)
        for ent in entities:
            by_entity[ent].append(score)
        for tag in tags:
            if tag not in {"#зіркиua", "#українськізірки", "#шоубізнес", "#новинишоубізнесу", "#плітки"}:
                by_tag[tag].append(score)
        ts = item["timestamp"]
        if ts:
            try:
                dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=UTC)
                by_hour[dt.astimezone(KYIV_TZ).hour].append(score)
            except ValueError:
                pass

    ranked = sorted(enriched, key=lambda p: (p["viral_score"], p["shares"], p["likes"]), reverse=True)
    top_posts = ranked[:10]
    weak_posts = list(reversed(ranked[-5:])) if len(ranked) >= 6 else []

    def _avg_table(bucket: dict[Any, list[float]], min_count: int = 1) -> list[dict[str, Any]]:
        rows = [
            {"key": k, "posts": len(v), "avg_score": round(sum(v) / len(v), 1)}
            for k, v in bucket.items()
            if len(v) >= min_count
        ]
        rows.sort(key=lambda r: (r["avg_score"], r["posts"]), reverse=True)
        return rows

    top_entities = _avg_table(by_entity)[:10]
    top_formats = _avg_table(by_format)
    top_tags = _avg_table(by_tag)[:10]
    best_hours = _avg_table(by_hour)[:5]

    boost_entities = [r["key"] for r in top_entities if r["avg_score"] > 0][:8]
    top_tag_names = [r["key"] for r in top_tags if r["avg_score"] > 0][:6]
    winning_headlines = [p["headline"] for p in top_posts[:4] if p.get("headline")]

    prompt_parts: list[str] = []
    if boost_entities:
        prompt_parts.append("Найкраще заходять зірки: " + ", ".join(boost_entities[:6]) + ".")
    if top_tag_names:
        prompt_parts.append("Найвищий відгук дають теми: " + ", ".join(top_tag_names[:5]) + ".")
    if winning_headlines:
        prompt_parts.append("Приклади заголовків-лідерів за лайками/репостами: " + " | ".join(winning_headlines[:3]) + ".")
    prompt_context = " ".join(prompt_parts)

    followers = int(account.get("followers_count") or 0)
    n = max(len(enriched), 1)
    return {
        "updated_at": datetime.now(UTC).isoformat(),
        "account": {
            "username": account.get("username") or "",
            "followers": followers,
            "follows": int(account.get("follows_count") or 0),
            "media_count": int(account.get("media_count") or 0),
        },
        "totals": {
            "analyzed_posts": len(enriched),
            "likes": tot_likes,
            "comments": tot_comments,
            "shares": tot_shares,
            "saved": tot_saved,
            "reach": tot_reach,
            "views": tot_views,
            "avg_likes": round(tot_likes / n, 1),
            "avg_shares": round(tot_shares / n, 1),
            "avg_saved": round(tot_saved / n, 1),
            "avg_reach": round(tot_reach / n, 1),
        },
        "top_posts": top_posts,
        "weak_posts": weak_posts,
        "top_entities": top_entities,
        "top_formats": top_formats,
        "top_tags": top_tags,
        "best_kyiv_hours": best_hours,
        "boost_entities": boost_entities,
        "prompt_context": prompt_context,
    }


def load_performance_context(db: Database) -> dict[str, Any]:
    return db.get_channel_settings(PERFORMANCE_CONTEXT_KEY) or {}


class InstagramAnalyticsService:
    """Collects live Instagram likes/comments/shares/saves/reach and stores feedback context in DB."""

    def __init__(self, settings: Settings, db: Database, session: requests.Session | None = None):
        self.settings = settings
        self.db = db
        self.http = session or requests.Session()
        self._last_insights_error: str = ""
        self._insights_ok_count: int = 0
        self._insights_err_count: int = 0

    def _fetch_insights(self, base: str, token: str, media_id: str, media_type: str) -> dict[str, int]:
        out: dict[str, int] = {}
        metric_sets = [
            "reach,saved,shares,views",
            "reach,saved,shares",
            "reach,saved",
        ]
        last_err = ""
        for metrics in metric_sets:
            try:
                resp = self.http.get(
                    f"{base}/{media_id}/insights",
                    params={"metric": metrics, "access_token": token},
                    timeout=15,
                )
                if not resp.ok:
                    try:
                        err_obj = (resp.json() or {}).get("error") or {}
                        msg = str(err_obj.get("message") or resp.text[:160])
                        code = err_obj.get("code")
                        last_err = f"HTTP {resp.status_code} (code={code}): {msg}" if code is not None else f"HTTP {resp.status_code}: {msg}"
                    except Exception:
                        last_err = f"HTTP {resp.status_code}"
                    continue
                data = resp.json().get("data") or []
                for entry in data:
                    name = str(entry.get("name") or "")
                    vals = entry.get("values") or []
                    if name and vals and isinstance(vals[0], dict):
                        val = vals[0].get("value")
                        if isinstance(val, (int, float)):
                            out[name] = int(val)
                if out:
                    self._insights_ok_count += 1
                    return out
            except Exception as exc:
                last_err = str(exc)[:160]
                continue
        if last_err:
            self._insights_err_count += 1
            if not self._last_insights_error:
                self._last_insights_error = last_err
        return out

    def _resolved_token(self) -> str:
        env_token = (self.settings.instagram_access_token or "").strip()
        if not env_token:
            return ""
        stored = self.db.get_channel_settings("instagram_token") or {}
        if stored.get("token") and stored.get("source_token") == env_token:
            return str(stored["token"]).strip()
        return env_token

    def collect_and_save(self, *, limit: int = 40) -> dict[str, Any]:
        token = self._resolved_token()
        user_id = (self.settings.instagram_user_id or "").strip()
        if not token or not user_id:
            return {"ok": False, "reason": "missing_instagram_credentials"}

        base = _graph_base(token)
        acc_resp = self.http.get(
            f"{base}/{user_id}",
            params={"fields": "username,followers_count,follows_count,media_count", "access_token": token},
            timeout=20,
        )
        acc_resp.raise_for_status()
        account = acc_resp.json()

        media_resp = self.http.get(
            f"{base}/{user_id}/media",
            params={
                "fields": "id,caption,media_type,media_product_type,timestamp,permalink,like_count,comments_count",
                "limit": max(1, min(limit, 50)),
                "access_token": token,
            },
            timeout=25,
        )
        media_resp.raise_for_status()
        media_items = media_resp.json().get("data") or []

        self._last_insights_error = ""
        self._insights_ok_count = 0
        self._insights_err_count = 0

        for post in media_items:
            mid = str(post.get("id") or "")
            if not mid:
                continue
            ins = self._fetch_insights(base, token, mid, str(post.get("media_type") or ""))
            post.update(ins)

        insights_status = "ok"
        if media_items and self._insights_ok_count == 0 and self._insights_err_count > 0:
            err_lower = self._last_insights_error.casefold()
            if any(k in err_lower for k in ("permission", "10)", "200)", "instagram_manage_insights", "capability", "403")):
                insights_status = "missing_permission"
            else:
                insights_status = "unavailable"
            log.warning(
                "instagram_insights_unavailable",
                status=insights_status,
                error=self._last_insights_error,
                hint="Enable instagram_manage_insights permission in Meta Developers and refresh INSTAGRAM_STARS_ACCESS_TOKEN",
            )

        report = analyze_posts_payload(account, media_items)
        report["insights_status"] = insights_status
        report["insights_error"] = self._last_insights_error
        # Save compact feedback context in DB so future runs immediately adapt scoring & prompts.
        self.db.save_channel_settings(
            {
                "updated_at": report["updated_at"],
                "account": report["account"],
                "totals": report["totals"],
                "boost_entities": report["boost_entities"],
                "top_formats": report["top_formats"],
                "top_tags": report["top_tags"],
                "best_kyiv_hours": report["best_kyiv_hours"],
                "prompt_context": report["prompt_context"],
                "insights_status": insights_status,
                "insights_error": self._last_insights_error,
            },
            key=PERFORMANCE_CONTEXT_KEY,
        )
        log.info(
            "instagram_analytics_synced",
            username=report["account"]["username"],
            followers=report["account"]["followers"],
            posts=report["totals"]["analyzed_posts"],
            likes=report["totals"]["likes"],
            shares=report["totals"]["shares"],
            saved=report["totals"]["saved"],
        )
        return {"ok": True, **report}
