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
from app.intake.optics.normal_lamps import (
    _inspection_digits,
    _lamp_on,
    _retry_code,
    _small_led_code,
    _small_panel,
)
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


def test_caption_typo_needs_aligned_agreeing_ocr(monkeypatch):
    from app.intake.optics import value_span
    from app.intake.optics.reader import _verify_merged_row

    label = dict(
        text="모멜명: 거꾸로 NEW 콘덴싱 P1O-14HW",
        score=0.93,
        complete=True,
        bbox=(0.1, 0.1, 0.9, 0.2),
    )
    caption, value = (0.1, 0.1, 0.25, 0.2), (0.7, 0.1, 0.9, 0.2)

    def check(other="P10-14HW", box=value):
        read = Mock(side_effect=[("P10-14HW", 0.97), (other, 0.93)])
        monkeypatch.setattr(value_span, "recognize_two_views", read)
        return _verify_merged_row([label], caption, box, None, None, Mock())

    assert check()["model"] == "P10-14HW"
    assert check("P10-24HW") is None
    assert check(box=(0.7, 0.3, 0.9, 0.4)) is None
    label["text"] = "제조번호: P10-14HW"
    assert check() is None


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


def test_retry_requires_unique_local_digits_and_native_agreement(monkeypatch):
    read = Mock(side_effect=["E0", "31"])
    monkeypatch.setattr("app.intake.optics.reader._read_lcd_word", read)
    marker = dict(text="EO", bbox=(0.2, 0.3, 0.3, 0.4), score=0.8, complete=True)
    model = dict(marker, text="NR-20E")
    heat = dict(marker, text="난방")
    digits = dict(marker, text="37", bbox=(0.4, 0.3, 0.5, 0.4))
    clock = dict(digits, text="23", bbox=(0.8, 0.3, 0.9, 0.4))
    rows = [model, heat, marker, digits, clock]

    def retry(tokens):
        return _retry_code(None, tokens, None, lambda: 10)

    assert retry(rows) == ("E031", "NR-20E")
    read.side_effect = None
    read.return_value = "E1 08"
    assert retry([model, heat, dict(marker, text='E1 "08')]) == ("E108", "NR-20E")
    read.return_value = "E0"
    assert retry(rows + [digits]) is None
    assert retry(rows[1:]) is None
    assert retry(rows + [dict(heat, text="에어컨")]) is None
    assert retry([model, heat, digits]) is None
    read.return_value = None
    assert retry(rows) is None


def test_distant_digits_must_share_one_panel_and_row(monkeypatch):
    read = Mock(return_value="E0 19")
    monkeypatch.setattr("app.intake.optics.reader._read_lcd_word", read)
    panel = {"bbox": (0.1, 0.1, 0.35, 0.4), "class": "boiler_controller", "score": 0.8}
    left = dict(text="E0", bbox=(0.12, 0.17, 0.2, 0.2), complete=True, score=0.85)
    right = dict(left, text="19", bbox=(0.25, 0.17, 0.32, 0.2))
    for wrong in [
        dict(right, bbox=(0.5, 0.17, 0.6, 0.2)),
        dict(right, bbox=(0.25, 0.32, 0.33, 0.35)),
    ]:
        assert _small_led_code(None, [left, wrong], [panel], None, lambda: 10) is None
    read.assert_not_called()
    assert _small_led_code(None, [left, right], [panel], None, lambda: 10) == ("E019", None)


def test_numeric_retry_needs_inspection_light_not_operation_light(monkeypatch):
    monkeypatch.setattr("app.intake.optics.reader._read_lcd_word", Mock(return_value="07"))
    image = Image.new("RGB", (200, 200), "black")
    digits = dict(text="07", bbox=(0.45, 0.37, 0.55, 0.5), complete=True, score=1)
    rows = [
        digits,
        dict(digits, text="NR-20E"),
        dict(digits, text="온수"),
        dict(digits, text="운전", bbox=(0.2, 0.52, 0.28, 0.58)),
        dict(digits, text="점검", bbox=(0.7, 0.52, 0.78, 0.58)),
    ]
    assert _retry_code(image, rows, None, lambda: 10) is None
    labels = {t["text"]: t["bbox"] for t in rows}
    assert not _lamp_on(image, labels, digits["bbox"], operation=True)
    image.paste("yellow", (45, 94, 51, 100))
    assert _lamp_on(image, labels, digits["bbox"], operation=True)
    assert _retry_code(image, rows, None, lambda: 10) is None
    image.paste("red", (145, 94, 151, 100))
    assert not _lamp_on(image, labels, digits["bbox"], operation=True)
    assert _retry_code(image, rows, None, lambda: 10) == ("07", "NR-20E")


def test_stacked_fault_needs_er_above_digits_and_time_to_retry(monkeypatch):
    image = Image.new("RGB", (150, 100))
    row = dict(text="?", bbox=(0.35, 0.1, 0.55, 0.6), complete=True, score=0.5)
    tokens = [dict(row, text=t, score=1) for t in ["NRM-20S", "난방"]]
    locate = Mock(return_value=(image, [row]))
    read = Mock(side_effect=[None, "ER", "09"])
    monkeypatch.setattr("app.intake.optics.reader._read_lcd_word", read)
    assert _retry_code(image, tokens, None, lambda: 2, locate) is None
    locate.assert_not_called()
    assert _retry_code(image, tokens, None, lambda: 10, locate) is None
    assert _retry_code(image, tokens, None, lambda: 10, locate) == ("09", "NRM-20S")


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


def test_nameplate_maker_requires_a_supported_model_and_no_conflicting_brand():
    vision = PhotoReader()
    vision.caption_value_reader = Mock()
    install_scope_output(vision)

    def read(model, brand=None):
        result = vision.photo_observations(
            dict(photo_type="NAMEPLATE", manufacturer=brand, model=model, error_code=None), 5
        )
        return {o.fieldKey: o.value for o in result.observations if o.value}

    assert read("NCB354-22K") == {"manufacturer": "경동나비엔", "model": "NCB354-22K"}
    assert read("NCB354-22K", "KITURAMI") == {"manufacturer": "귀뚜라미"}
    assert not read("NCB355-22K")


def test_retry_needs_same_model_row_and_boiler_context(monkeypatch):
    photo = Image.new("RGB", (400, 600))
    reader = PhotoReader()
    reader.caption_value_reader = Mock()
    loc = Mock(names={0: "model_caption", 1: "model_value"})
    caption = {"class": "model_caption", "bbox": (0.1, 0.2, 0.3, 0.3)}
    value = {"class": "model_value", "bbox": (0.4, 0.2, 0.8, 0.3)}
    reader._ocr_tokens = lambda *_: [
        dict(text="KITURAMI", score=0.98, bbox=(0.2, 0.1, 0.4, 0.3), complete=True),
        dict(text="모델명: P1O-14HW", score=0.98, bbox=(0.1, 0.4, 0.8, 0.6), complete=True),
    ]
    monkeypatch.setattr(
        "app.intake.optics.value_span.recognize_two_views",
        lambda *_args, **_kwargs: ("P10-14HW", 0.99),
    )
    context = Mock(return_value=True)
    monkeypatch.setattr("app.intake.optics.plate_fields.boiler_context", context)

    def read(first, seconds=15):
        reader._nameplate_detections = Mock(side_effect=[[first], [caption, value]])
        return reader._bounded_panel(
            photo,
            (0, 0, 1, 1),
            None,
            row_locator=loc,
            remaining=lambda: seconds,
        )

    assert read(value)["model"] == "P10-14HW"
    assert read(dict(value, bbox=(0.4, 0.5, 0.8, 0.6))) is None
    assert read(value, 5) is None
    context.return_value = False
    assert read(value) is None


def test_merged_model_row_requires_a_label_and_two_agreeing_readers(monkeypatch):
    from app.intake.optics.reader import _verify_merged_row

    def check(row, other="NCB354-22K"):
        read = Mock(side_effect=[("NCB354-22K", 0.99), (other, 0.99)])
        monkeypatch.setattr("app.intake.optics.value_span.recognize_two_views", read)
        token = dict(text=row, complete=True, score=0.99, bbox=(0, 0, 1, 1))
        return _verify_merged_row([token], (0, 0, 0.3, 1), (0.3, 0, 1, 1), None, None, None)

    assert check("I모멜명:NCB354-22K")["model"] == "NCB354-22K"
    assert not check("모터명:NCB354-22K")
    assert not check("모멜명:XXNCB354-22K")
    assert not check("모멜명:NCB354-22K", "NCB354-27K")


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
    load.assert_called_once_with(Path("/models/selected"), None)
    assert photo_vision.analyze_photo(photo, remaining, settings=settings) is reader.return_value
    reader.assert_called_once_with(image, 12, remaining)
