import hashlib
from pathlib import Path
from unittest.mock import Mock

import pytest
from PIL import Image

from app.core.config import Settings
from app.intake import optics, photo_vision
from app.intake.contracts import Photo
from app.intake.optics.families import family_for, normalize, table
from app.intake.optics.learned_display import display_code
from app.intake.optics.normal_lamps import _small_panel
from app.intake.optics.reader import PhotoReader, _lcd_word
from app.intake.optics.scope_output import install_scope_output
from app.intake.vision_rules import MODEL_LABEL


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("ER 01", "01"),
        ("E003", "E003"),
        ("A6", "A6"),
        ("9", None),
        ("ER 1", "1"),
        ("29°C", None),
        ("ER", None),
        ("", None),
    ],
)
def test_lcd_code_preserves_zeros_and_rejects_temperature_fragments(text, expected):
    assert display_code(text) == expected


def test_lcd_retry_needs_one_complete_word_and_separate_temperature_on_partial_screen():
    screen = (0.2, 0.2, 0.8, 0.8)
    word = dict(text="R6", bbox=(0.25, 0.3, 0.4, 0.6), score=0.8, complete=True)
    temp = dict(word, text="23℃", bbox=(0.5, 0.3, 0.7, 0.6))
    assert _lcd_word([word, temp], screen, beside_temperature=True) == word["bbox"]
    assert _lcd_word([word], screen, beside_temperature=True) is None
    assert _lcd_word([word, dict(temp, bbox=word["bbox"])], screen, beside_temperature=True) is None
    assert _lcd_word([temp], screen) is None
    assert _lcd_word([word, dict(temp, text="E03")], screen) is None
    assert _lcd_word([dict(word, complete=False)], screen) is None
    assert _lcd_word([dict(word, bbox=(0.0, 0.1, 0.2, 0.6))], screen) is None


def test_nameplate_does_not_complete_an_unknown_model_from_a_near_match():
    assert MODEL_LABEL.fullmatch("모 델 명 : ")
    families = [item["supported_family"] for item in table()]
    assert len(set(families)) == 15
    assert family_for(normalize("NCB353-18K-LNG"), families) == "NCB353"
    vision = PhotoReader()
    install_scope_output(vision)
    for model, expected in [("NCB353-18K-LNG", "NCB353-18K-LNG"), ("NCB355-18K-LNG", None)]:
        result = vision.photo_observations(
            dict(photo_type="NAMEPLATE", manufacturer="KD_NAVIEN", model=model, error_code=None),
            12,
        )
        fields = {o.fieldKey: o for o in result.observations}
        assert fields["manufacturer"].value == "경동나비엔"
        assert fields["model"].value == expected
        if not expected:
            assert fields["model"].unconfirmedReason == "PHOTO_UNREADABLE"


def test_reframe_only_one_small_ambiguous_panel_with_its_own_display():
    panel = dict(bbox=(0.1, 0.2, 0.4, 0.7), score=0.55, **{"class": "ac_remote"})
    lcd = dict(bbox=(0.15, 0.25, 0.35, 0.4), score=0.2, **{"class": "display"})
    inside = PhotoReader._inside
    assert _small_panel([panel, lcd], inside) == panel["bbox"]
    assert _small_panel([panel], inside) is None
    assert _small_panel([panel, lcd, lcd], inside) is None
    assert _small_panel([dict(panel, score=0.9), lcd], inside) is None
    assert _small_panel([dict(panel, bbox=(0, 0, 1, 1)), lcd], inside) is None
    assert _small_panel([panel, dict(lcd, bbox=(0.4, 0.4, 0.6, 0.6))], inside) is None
    assert _small_panel([panel, lcd, {**panel, "class": "water_meter"}], inside) is None


def test_detector_releases_the_last_photo_without_mutating_returned_results():
    frame = object()
    delivered = [frame]
    predictor = Mock(batch=[frame], dataset=[frame], results=delivered)
    optics._release_frames(predictor)
    assert predictor.batch is predictor.dataset is predictor.results is None
    assert delivered == [frame]


def test_release_refuses_wrong_manifest_or_corrupt_weights(tmp_path, monkeypatch):
    manifest = tmp_path / "sha256.json"
    asset = tmp_path / "state.pt"
    asset.write_bytes(b"model")
    manifest.write_text('{"state.pt":"' + hashlib.sha256(b"model").hexdigest() + '"}')
    with pytest.raises(ValueError, match="목록"):
        optics.load(tmp_path)
    monkeypatch.setattr(
        optics, "MANIFEST_SHA256", hashlib.sha256(manifest.read_bytes()).hexdigest()
    )
    optics.verify_assets(tmp_path)
    asset.write_bytes(b"other")
    with pytest.raises(ValueError, match="state.pt"):
        optics.load(tmp_path)


def test_opt_in_reader_receives_only_decoded_image_and_original_photo_id(monkeypatch):
    settings = Settings(
        _env_file=None,
        photo_s3_bucket="test-photos",
        photo_yolo_model="original.pt",
        photo_ocr_models_dir="original",
        photo_optics_dir="/models/selected",
    )
    image = Image.new("RGB", (64, 32))
    reader = Mock()
    load = Mock(return_value=reader)
    monkeypatch.setattr(optics, "load", load)
    monkeypatch.setattr(photo_vision, "fetch_photo", Mock(return_value=b"test"))
    monkeypatch.setattr(photo_vision, "decode_photo", Mock(return_value=image))
    photo = Photo(photoId=12, messageId=1, imageUrl="https://example.org/test.jpg")
    remaining = Mock(return_value=10)
    photo_vision.warm_vision(settings)
    load.assert_called_once_with(Path("/models/selected"))
    assert photo_vision.analyze_photo(photo, remaining, settings=settings) is reader.return_value
    reader.assert_called_once_with(image, 12, remaining)
