import analyzer
import main  # noqa: F401
import style
import subtitles  # noqa: F401
import video_editor  # noqa: F401


def test_categories_exist():
    assert analyzer.CATEGORIES


def test_normalize_style_keys():
    result = style.normalize_style({})
    for key in ("subs", "title", "logo"):
        assert key in result
