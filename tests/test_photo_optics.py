import hashlib
from collections import Counter
from pathlib import Path
from unittest.mock import Mock

import pytest
from PIL import Image

from app.core.config import Settings
from app.intake import optics, photo_vision
from app.intake.contracts import Photo
from app.intake.optics.controller_route import _select
from app.intake.optics.families import family_for, normalize, table
from app.intake.optics.learned_display import display_code
from app.intake.optics.normal_lamps import _inspection_digits, _small_panel
from app.intake.optics.reader import PhotoReader, _closeup_row, _lcd_word, _separate_setpoint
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


def test_room_panel_must_distinguish_single_setting_from_actual_temperature():
    left = dict(text="96", score=0.8, complete=True, bbox=(0.1, 0.2, 0.3, 0.5))
    right = dict(left, text="25", score=0.99, bbox=(0.4, 0.25, 0.8, 0.8))
    setting = dict(right, text="설정", bbox=(0.5, 0.24, 0.6, 0.35))
    unit = dict(right, text="C", bbox=(0.8, 0.25, 0.9, 0.35))
    panel = [left, right, setting, unit]
    assert _separate_setpoint(panel, "96", "25")
    assert not _separate_setpoint(panel, "25", "96")
    assert not _separate_setpoint(panel[:-1], "96", "25")
    assert not _separate_setpoint([*panel, dict(left, text="실내 온도")], "96", "25")
    assert not _separate_setpoint([*panel, right], "96", "25")


def test_closeup_retry_rejects_partial_or_multiple_rows_and_distant_screens():
    screen = (0.02, 0.03, 0.98, 0.97)
    row = dict(text="Fr GI", bbox=(0.1, 0.25, 0.9, 0.6), score=0.4, complete=True)
    assert _closeup_row([row], screen) == row["bbox"]
    assert _closeup_row([row, row], screen) is None
    assert _closeup_row([dict(row, complete=False)], screen) is None
    assert _closeup_row([row], (0.1, 0.2, 0.9, 0.7)) is None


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


def test_small_controller_fragment_requires_one_enclosure_and_one_separate_display():
    button = {"class": "boiler_controller", "bbox": (0.55, 0.5, 0.7, 0.6), "score": 0.6}
    panel = dict(button, bbox=(0.03, 0.03, 0.95, 0.95), score=0.9)
    lcd = {"class": "display", "bbox": (0.15, 0.15, 0.45, 0.4), "score": 0.8}

    def select(rows, devices, screens):
        return _select(
            rows,
            lambda: devices,
            lambda: screens,
            PhotoReader._inside,
            Counter(),
            recover_conflict=True,
        )

    assert select([button], [panel], [lcd]) == [panel, lcd]
    for devices, screens in [
        ([panel, panel], [lcd]),
        ([panel], [lcd, lcd]),
        ([dict(panel, score=0.7)], [lcd]),
        ([dict(panel, bbox=(0.1, 0.1, 0.5, 0.45))], [lcd]),
        ([panel], [dict(lcd, bbox=button["bbox"])]),
    ]:
        assert select([button], devices, screens) == [button]
    for extra in (button, {**button, "class": "gas_meter"}, {**button, "class": "ac_remote"}):
        assert select([button, extra], [panel], [lcd]) == [button, extra]


def test_inspection_retry_requires_one_logo_and_one_complete_code_above_both_lamps():
    screen = (0.2, 0.1, 0.8, 0.85)
    logo = dict(text="경동 나비엔", bbox=(0.3, 0.2, 0.7, 0.25), score=0.94, complete=True)
    code = dict(logo, text="03", bbox=(0.4, 0.3, 0.6, 0.5), score=0.99)
    left = dict(logo, text="운전", bbox=(0.3, 0.6, 0.4, 0.7))
    right = dict(logo, text="점검", bbox=(0.6, 0.6, 0.7, 0.7))

    def read(*tokens):
        return _inspection_digits(tokens, screen, PhotoReader._inside)

    assert read(right, left, code, logo) == code
    for token in (dict(code, text="29℃"), dict(code, complete=False), dict(code, score=0.8)):
        assert read(logo, token, left, right) is None
    assert read(logo, code, left) is None
    assert read(logo, code, left, right, code) is None
    assert read(logo, code, left, right, dict(logo, text="귀뚜라미", bbox=(0, 0, 0.1, 0.1))) is None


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
