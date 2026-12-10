from app.models import NormalizedItem
from app.services import stars_editorial as ed
from app.services.rewrite import RewriteService


def _item(title: str, category: str = "other", entities=("NK",), raw_body: str = "", snippet: str = "") -> NormalizedItem:
    return NormalizedItem(
        source_name="TSN Glamur", title=title, url=f"https://tsn.ua/{abs(hash(title))}", canonical_url="https://tsn.ua/x",
        fingerprint=title, similarity_key=title, category=category, matched_entities=list(entities),
        raw_body=raw_body, raw_snippet=snippet,
    )


def test_format_is_chosen_by_story_type() -> None:
    assert ed.detect_format(_item("Настя Каменських оголосила тур Україною", "concerts")) == ed.MUSIC
    assert ed.detect_format(_item("Блогерка звинуватила співака у брехні", "scandal")) == ed.DRAMA
    assert ed.detect_format(_item("Співачка вийшла заміж за бізнесмена", "relationships")) == ed.PERSONAL
    assert ed.detect_format(_item("Відео з концерту набрало мільйон переглядів у TikTok", "social")) == ed.VIRAL
    assert ed.detect_format(_item("Терміново: співака госпіталізували", "other")) == ed.BREAKING


def test_question_does_not_repeat_recent_posts() -> None:
    item = _item("Співачка вийшла заміж", "relationships")
    first = ed.pick_question(item, ed.PERSONAL)
    second = ed.pick_question(item, ed.PERSONAL, recent_texts=[f"...\n<i>{first}</i>\n..."])
    assert first != second and second in ed.QUESTIONS[ed.PERSONAL]


def test_hashtags_are_two_or_three_with_the_star() -> None:
    assert ed.stars_hashtags(_item("x", entities=["MONATIK"]), "#квитки #концерти") == "#квитки #концерти #MONATIK"
    assert ed.stars_hashtags(_item("x", entities=["Tina Karol"]), "#стосунки") == "#стосунки #ТінаКароль"
    assert ed.stars_hashtags(_item("x", entities=["NK"]), "#шоубіз") == "#шоубіз #НастяКаменських"


def test_fallback_post_ends_with_question_source_and_hashtags() -> None:
    item = _item(
        "Тіна Кароль вперше показала нового коханого", "relationships", entities=["Tina Karol"],
        snippet="Співачка опублікувала спільне фото з прогулянки. Фани засипали її компліментами.",
    )
    text = RewriteService(content_scope="stars").rewrite(item).text
    lines = text.splitlines()
    assert lines[-1] == "#стосунки #ТінаКароль"
    assert any(line.startswith("<i>") and line.endswith("?</i>") for line in lines)
    assert "tsn.ua" in text


def test_llm_editorial_payload_builds_the_post() -> None:
    svc = RewriteService(content_scope="stars")
    svc.recent_texts = ["<i>Як думаєте, це надовго?</i>"]
    item = _item("Тіна Кароль і новий коханий", "relationships", entities=["Tina Karol"])
    result = svc._coerce_result(
        {
            "format": "PERSONAL LIFE",
            "headline": "Тіна Кароль вперше показала обранця",
            "lead": "Співачка опублікувала спільне фото з прогулянки Києвом.",
            "context": "Раніше вона не коментувала чутки про новий роман.",
            "reaction": None,
            "question": "Як думаєте, це надовго?",  # used recently: must be replaced
        },
        item,
    )
    assert result.text.startswith("<b>Тіна Кароль вперше показала обранця</b>")
    assert "Раніше вона не коментувала" in result.text and "None" not in result.text
    assert "Як думаєте, це надовго?" not in result.text and "?</i>" in result.text
