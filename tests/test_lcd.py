from types import SimpleNamespace

import pytest
from PIL import Image

from app.intake.optics import lcd


def block(text, box=(0.2, 0.2, 0.4, 0.3)):
    return {"p": 0.85, "ocr": [(text, 0.99)] * 3, "box": box}


def test_vote_needs_two_distinct_scales_and_rejects_conflicts():
    left, right = block("E5"), block("15", (0.5, 0.2, 0.6, 0.3))
    assert not lcd.decide({352: [left, right]})
    assert lcd.decide({352: [left, right], 448: [right]}) == "E515"
    assert lcd.decide({352: [block("E001")], 448: [block("E001")]}) == "E001"
    assert not lcd.decide({i: [block("E001" if i % 2 else "E101")] for i in range(4)})
    assert lcd.decide({i: [left, block("15", (0.5, 0.5, 0.6, 0.6))] for i in range(2)}) != "E515"


def test_doubled_digit_needs_both_banks_and_separate_numeric_confirmation():
    reads = {
        352: [block("E22")],
        448: [block("E22"), block("E2")],
        640: [block("22", (0.5, 0.2, 0.7, 0.3))],
    }
    assert lcd.decide(reads) == "E22"
    reads[768] = [block("222", (0.35, 0.2, 0.7, 0.3))]
    assert lcd.decide(reads) == "E222"
    assert not lcd.decide({i: [block("E2")] for i in range(3)})


def test_suffix_and_narrow_digit_require_independent_confirmations():
    for merged in ("0622", "0E22", "06", "22", "E2"):
        assert lcd.unsafe_fallback(merged, merged)
    for code in ("08E", "E122", "BR01"):
        assert not lcd.unsafe_fallback(code, code)
    assert not lcd.unsafe_fallback("06", "ER 06")
    assert not lcd.decide({352: [block("03E")]})
    assert lcd.decide({352: [block("03E")], 544: [block("03E")]}) == "03E"
    weak = dict(block("E17"), p=0.12)
    other = dict(block("E1"), ocr=[("E1", 0.99), ("E1", 0.98), ("E17", 0.95)])
    assert not lcd._narrow_end({352: [weak, other]})
    assert lcd._narrow_end({352: [weak], 544: [other]}) == "E17"
    assert not lcd._narrow_end({352: [weak], 544: [other, block("E18")]})


def test_dim_indicator_requires_label_and_agreeing_digits():
    image = Image.new("RGB", (200, 200), "black")
    image.paste((230, 110, 130), (85, 115, 95, 119))
    labels = [
        {"text": s, "complete": True, "score": 0.99, "bbox": (0.4, t, 0.5, t + 0.08)}
        for s, t in [("확인", 0.6), ("운전", 0.35)]
    ]
    reads = {i: [block("02")] for i in (352, 448)}
    assert not lcd._inspection(image, labels[:1], reads, "02")
    assert lcd._inspection(image, labels, reads, "02")
    reads[544] = [block("08")]
    assert not lcd._inspection(image, labels, reads, "02")


def test_exposure_adjustment_preserves_neutral_colors_and_skips_black_and_daylight():
    normal = Image.new("RGB", (64, 64), "white")
    black = Image.new("RGB", (64, 64), "black")
    dim = Image.new("RGB", (64, 64), (80, 80, 80))
    assert lcd.compensate_dim(normal) is normal
    assert lcd.compensate_dim(black) is black
    assert lcd.compensate_dim(dim).getpixel((0, 0)) == (200, 200, 200)
    assert dim.getpixel((0, 0)) == (80, 80, 80)


def test_horizontal_bar_needs_red_inspection_not_green_operation_or_temperature():
    image = Image.new("RGB", (300, 240), "white")
    labels = [
        {"text": text, "complete": True, "score": 0.98, "bbox": (0.5, 0.4, 0.57, 0.45)}
        for text in ("NAVIEN", "난방", "온수", "운전")
    ]
    rows = {s: [block("27")] for s in (352, 448, 544)}
    bar = (67, 99, 91, 105)
    for color in ("grey", "lime", "red"):
        image.paste(color, bar)
        assert lcd._inspection(image, labels, rows, "27") == (color == "red")
    assert not lcd._inspection(image, labels[:-1], rows, "27")
    assert not lcd._inspection(image, [*labels, dict(labels[0], text="27°C")], rows, "27")


def test_dim_retry_requires_unanimous_previously_seen_full_code(monkeypatch):
    monkeypatch.setattr(lcd, "_lit_segments", lambda crop, red: crop)
    original = [("A7", 0.8), ("A1", 0.8), ("A", 0.8)]
    row = {"ocr": original}
    ocr = SimpleNamespace(predict=lambda **kw: results)
    for guesses in [("A",) * 3, ("A4",) * 3, ("A7", "A7", "A1"), ("A7",) * 3]:
        results = [
            SimpleNamespace(json={"res": {"rec_text": s, "rec_score": 0.99}}) for s in guesses
        ]
        lcd._retry_segments(row, [1, 2, 3], ocr)
        assert row["ocr"] == ([("A7", 0.99)] * 3 if guesses == ("A7",) * 3 else original)


@pytest.mark.parametrize("model", ["NR-10E", "NR-1OE", "NR-20E", "NR-IOE", "NR-1QE"])
def test_operation_and_check_lamps_need_separate_evidence(model):
    panel = Image.new("RGB", (300, 240), "black")
    reads = {s: [block("10")] for s in (352, 448)}
    labels = [
        {"text": text, "complete": True, "score": 0.92, "bbox": (0.1, 0.1, 0.15, 0.15)}
        for text in (model, "온수조절")
    ]
    panel.paste("red", (65, 50, 115, 69))
    assert not lcd._inspection(panel, labels, reads, "10")
    panel.paste("red", (70, 83, 80, 86))
    assert not lcd._inspection(panel, labels, reads, "10")
    panel.paste("black", (70, 83, 80, 86))
    panel.paste((175, 42, 20), (99, 83, 109, 86))
    assert not lcd._inspection(panel, labels, reads, "10")
    panel.paste((180, 150, 120), (90, 78, 120, 93))
    panel.paste((225, 46, 25), (99, 83, 109, 86))
    assert not lcd._inspection(panel, labels, reads, "10")
    panel.paste("black", (90, 78, 120, 93))
    panel.paste("red", (99, 83, 109, 86))
    assert lcd._inspection(panel, labels, reads, "10")
    assert lcd._inspection(panel, labels[:1], reads, "10") == (model in {"NR-10E", "NR-20E"})
    assert not lcd._inspection(panel, labels[1:], reads, "10")
    assert not lcd._inspection(
        panel, [dict(labels[0], bbox=(0.7, 0.3, 0.8, 0.4)), labels[1]], reads, "10"
    )
    panel.paste("lime", (70, 83, 80, 86))
    assert not lcd._inspection(panel, labels, reads, "10")


def test_unreadable_brand_requires_a_panel_illuminated_row_and_isolated_fault_lamp():
    from PIL import ImageDraw

    panel = (0, 0, 1, 1)
    image = Image.new("RGB", (320, 320), "white")
    image.paste("black", (112, 55, 208, 175))
    digits = (0.45, 0.30, 0.55, 0.40)
    reads = {s: [block("18", digits)] for s in (352, 448, 544)}

    def check(tokens=()):
        return lcd._inspection(image, tokens, reads, "18", panel)

    image.paste("red", (164, 141, 172, 146))
    assert not check()
    ImageDraw.Draw(image).line((150, 99, 150, 125), fill="yellow", width=4)
    assert check()
    image.paste((252, 255, 3), (166, 142, 170, 145))
    assert check()
    image.paste("lime", (166, 142, 170, 145))
    assert not check()
    image.paste("red", (166, 142, 170, 145))
    assert not lcd._inspection(image, [], reads, "18")
    assert not check([dict(text="설정온도", score=0.95, complete=True, bbox=digits)])
    image.paste("lime", (148, 141, 156, 146))
    assert not check()
    image.paste("black", (144, 136, 176, 156))
    assert not check()


def test_inspection_not_combustion_below_digits(monkeypatch):
    panel = Image.new("RGB", (300, 240), "black")
    reads = {s: [block("28")] for s in (352, 448, 544)}
    labels = [
        {"text": text, "complete": True, "score": 0.95, "bbox": box}
        for text, box in [
            ("NR-5S", (0.2, 0.13, 0.3, 0.18)),
            ("점검-", (0.1, 0.32, 0.2, 0.37)),
            ("-연 소", (0.4, 0.32, 0.5, 0.37)),
        ]
    ]
    panel.paste("red", (65, 79, 73, 85))
    assert lcd._inspection(panel, labels, reads, "28")
    monkeypatch.setattr(lcd, "_vertical_display", lambda *_: True)
    assert lcd._inspection(panel, labels, reads, "28", (0, 0, 1, 1))
    assert not lcd._inspection(panel, labels[1:], reads, "28")
    panel.paste("lime", (95, 79, 103, 85))
    assert not lcd._inspection(panel, labels, reads, "28")
    panel.paste("black", (65, 79, 73, 85))
    assert not lcd._inspection(panel, labels, reads, "28")
    panel.paste("red", (95, 79, 103, 85))
    assert not lcd._inspection(panel, labels, reads, "28", (0, 0, 1, 1))


def test_temperature_beside_error_marker_is_not_a_code(monkeypatch):
    controller = {"class": "boiler_controller", "score": 0.9, "bbox": (0, 0, 1, 1)}
    label = {"text": "설정온도", "complete": True, "score": 0.99, "bbox": (0.3, 0.15, 0.4, 0.2)}
    vision = SimpleNamespace(
        controller=SimpleNamespace(predict=lambda **kwargs: [[controller]]),
        _detections=lambda rows, *args: rows,
        _ocr_tokens=lambda *args: [label],
    )
    rows = {s: [block("Er27")] for s in (352, 448)}
    monkeypatch.setattr(lcd, "_blurry", lambda im: False)

    def read():
        return lcd.read_panel(
            vision, Image.new("RGB", (300, 300)), None, lambda: 10, lambda *args: ("ER27", rows)
        )

    result = read()
    assert result["error_code"] is None and result["guidance"]["reason"] == "UNREADABLE"
    label.update(text="설정윈도", score=0.51, bbox=(0.32, 0.15, 0.39, 0.21))
    assert read()["error_code"] is None
    label["bbox"] = (0.72, 0.15, 0.83, 0.2)
    assert read()["error_code"] == "27"
    label.update(text="현재온도", score=0.99, bbox=(0.2, 0.15, 0.4, 0.2))
    monkeypatch.setattr(lcd, "_inspection", lambda *args: True)
    assert (
        lcd.read_panel(
            vision,
            Image.new("RGB", (300, 300)),
            None,
            lambda: 10,
            lambda *args: ("01", {s: [block("01")] for s in (352, 448)}),
        )["error_code"]
        == "01"
    )


def test_distant_code_requires_matching_logo_and_print_in_one_screen(monkeypatch):
    panel = {"class": "display", "score": 0.82, "bbox": (0.1, 0.1, 0.5, 0.55)}
    labels = [
        {"text": text, "complete": True, "score": 0.92, "bbox": (0.2, y, 0.3, y + 0.06)}
        for text, y in [("NAVIEN", 0.13), ("E228", 0.22)]
    ]
    vision = SimpleNamespace(
        controller=SimpleNamespace(predict=lambda **kwargs: [[]]),
        _detections=lambda *args: [],
        _display_detections=lambda *args: [panel],
        _ocr_tokens=lambda *args: labels,
    )
    rows = {s: [block("E228", (0.2, 0.2, 0.3, 0.3))] for s in (544, 640)}
    monkeypatch.setattr(lcd, "_blurry", lambda im: False)

    def read():
        return lcd.read_panel(
            vision,
            Image.new("RGB", (800, 600)),
            None,
            lambda: 10,
            lambda *args: ("E228", rows),
            object(),
        )

    assert read()["error_code"] == "E228"
    labels[1]["text"] = "E229"
    assert read() is None
    labels[1]["text"] = "E228"
    labels[0]["bbox"] = (0.65, 0.18, 0.8, 0.22)
    assert read() is None


def test_room_panel_requires_repeated_er_and_one_display(monkeypatch):
    panel = {"class": "display", "score": 0.94, "bbox": (0.1, 0.12, 0.45, 0.55)}
    labels = [
        {"text": text, "complete": True, "score": 0.99, "bbox": (0.5, 0.4, 0.57, 0.45)}
        for text in ("방선택", "난방", "외출", "예약")
    ]
    vision = SimpleNamespace(
        controller=SimpleNamespace(predict=lambda **kwargs: [[]]),
        _detections=lambda *args: [],
        _display_detections=lambda *args: [panel],
        _ocr_tokens=lambda *args: labels,
    )
    rows = {s: [block("Er"), block("05", (0.2, 0.35, 0.4, 0.45))] for s in (352, 448)}
    monkeypatch.setattr(lcd, "_blurry", lambda im: False)

    def read():
        return lcd.read_panel(
            vision,
            Image.new("RGB", (300, 300)),
            None,
            lambda: 10,
            lambda *args: ("05", rows),
            object(),
        )

    assert read()["error_code"] == "05"
    panel["bbox"] = (0.1, 0.32, 0.45, 0.55)
    assert read() is None
    panel["bbox"] = (0.1, 0.12, 0.45, 0.55)
    rows[352].pop(0)
    assert read() is None


def test_lcd_weights_verified_before_load(tmp_path):
    (tmp_path / "best.pt").write_bytes(b"not the original model")
    with pytest.raises(ValueError, match="best.pt"):
        lcd.verify_lcd(tmp_path)


def test_bright_retry_only_checks_enclosure_and_keeps_original_ocr(monkeypatch):
    image = Image.new("RGB", (180, 150), "white")
    panel = {"class": "boiler_controller", "score": 0.82, "bbox": (0, 0, 1, 1)}
    calls = []

    def detect(source, **kwargs):
        calls.append(source)
        return [[] if source is image else [panel]]

    def tokens(scene, reader):
        assert scene is image
        return []

    vision = SimpleNamespace(
        controller=SimpleNamespace(predict=detect),
        _detections=lambda rows, *args: rows,
        _ocr_tokens=tokens,
    )
    monkeypatch.setattr(lcd, "_blurry", lambda im: False)

    def read(word):
        rows = {s: [block(word)] for s in (352, 448)}
        return lcd.read_panel(vision, image, None, lambda: 18, lambda *args: (word, rows))

    assert read("E351")["error_code"] == "E351"
    assert len(calls) == 2 and calls[0] is image and calls[1] is not image
    assert read("21") is None and len(calls) == 3
    panel["class"] = "hvac"
    assert read("E351") is None


def test_similar_brand_names_do_not_imply_a_supported_boiler():
    from app.intake.vision_text import NEGATIVE

    for label in ("DAESUNG HEAT ENERSYS", "DAESUNG HEATPUMP", "대성히트에너시스", "온수 매트"):
        assert NEGATIVE.search(label)
    assert not NEGATIVE.search("DAESUNG CELTIC DCR-21B")


def test_ambiguous_controller_spelling_is_not_published_as_a_model():
    from app.intake.photo_vision import photo_observations

    panel = dict(photo_type="CONTROLLER", manufacturer=None, error_code=None)
    for model in ("NCTR-5ON", "NCTR-50N"):
        result = photo_observations(dict(panel, controller_model=model), 7)
        item = next(o for o in result.observations if o.fieldKey == "controller_model")
        assert item.value == (None if model == "NCTR-5ON" else model)


def test_small_fault_needs_enclosing_controller_and_numeric_pair_is_held(monkeypatch):
    image = Image.new("RGB", (800, 600), "grey")
    panel = {"class": "boiler_controller", "score": 0.85, "bbox": (0.1, 0.1, 0.7, 0.9)}
    calls = []
    labels = []

    def detect(source, imgsz, **kwargs):
        calls.append(imgsz)
        return [[panel] if imgsz == 768 else []]

    vision = SimpleNamespace(
        controller=SimpleNamespace(predict=detect),
        _detections=lambda rows, *args: rows,
        _ocr_tokens=lambda *args: labels,
    )
    monkeypatch.setattr(lcd, "_blurry", lambda im: False)

    def read(word):
        rows = {s: [block(word, (0.2, 0.2, 0.29, 0.27))] for s in (352, 448)}
        return lcd.read_panel(vision, image, None, lambda: 15, lambda *args: (word, rows))

    assert read("E314")["error_code"] == "E314"
    assert calls == [384, 768]
    panel["bbox"] = (0.5, 0.5, 0.9, 0.9)
    assert read("E314") is None
    assert read("05") is None and calls[-2:] == [768, 384]
    labels.extend(
        {"text": s, "complete": True, "score": 0.99, "bbox": (0.18, 0.19, 0.42, 0.28)}
        for s in ("난방", "예약", "05 21")
    )
    held = read("05")
    assert held["error_code"] is None and held["guidance"]["reason"] == "UNREADABLE"
    assert read("07") is None


def test_vertical_closeup_requires_repeated_marker_and_fresh_logo_evidence(monkeypatch):
    image = Image.new("RGB", (160, 210), "grey")
    logo = ["Kiturami"]

    def tokens(scene, reader):
        return [
            {"text": s, "score": 0.97, "complete": True, "bbox": (0.2, 0.1, 0.8, 0.17)}
            for s in (("설정", "전원") if scene is image else logo)
        ]

    vision = SimpleNamespace(
        controller=SimpleNamespace(predict=lambda **kwargs: [[]]),
        _detections=lambda rows, *args: rows,
        _ocr_tokens=tokens,
    )
    monkeypatch.setattr(lcd, "_blurry", lambda im: False)
    rows = {i: [block("Er"), block("02", (0.2, 0.35, 0.4, 0.45))] for i in (352, 448)}

    def read():
        return lcd.read_panel(vision, image, None, lambda: 15, lambda *args: ("02", rows))

    assert read()["error_code"] == "02"
    logo[:] = ["다른 제품"]
    assert read() is None
    logo[:] = ["Kiturami"]
    rows[352].pop(0)
    assert read() is None


def test_weak_a_suffix_needs_controls_and_agreement_across_scales(monkeypatch):
    box = {"class": "boiler_controller", "score": 0.95, "bbox": (0, 0, 1, 1)}
    words = ["DSR-500", "난방수온도조절"]
    rows = {i: [block("A2")] for i in (352, 448, 544)}
    vision = SimpleNamespace(
        controller=SimpleNamespace(predict=lambda **kwargs: [[box]]),
        _detections=lambda detections, *args: detections,
        _ocr_tokens=lambda *args: [
            dict(text=w, bbox=(0.1, 0.5, 0.4, 0.6), score=0.99, complete=True) for w in words
        ],
    )
    monkeypatch.setattr(lcd, "_blurry", lambda im: False)

    def read(word=""):
        return lcd.read_panel(
            vision, Image.new("RGB", (256, 256)), None, lambda: 12, lambda *args: (word, rows)
        )

    rows[352][0]["ocr"][-1] = ("A", 0.94)
    rows[448][0]["ocr"] = [("A2", 0.92), ("A", 0.96), ("A", 0.83)]
    assert read()["error_code"] == "A2"
    rows[448][0]["ocr"][1] = ("A3", 0.93)
    assert read()["error_code"] is None
    rows[448] = [block("A2")]
    words.pop()
    assert read()["error_code"] is None
    box["class"] = "hvac"
    rows[352] = [block("A2")]
    assert read("A2") is None
    words[:] = ["난방수온도조절", "가동 물보충 외출", "온수"]
    assert read("A2")["error_code"] == "A2"
    words.append("에어컨")
    assert read("A2") is None


def test_wide_rows_need_independent_reads_and_unanimous_recheck(monkeypatch):
    class Frame:
        shape = (200, 300, 3)

        def __getitem__(self, slices):
            return slices

    rows = {i: [block("E12")] for i in (352, 448)}
    retries = [SimpleNamespace(json={"res": {"rec_text": "E12", "rec_score": 0.97}})] * 4
    ocr = SimpleNamespace(predict=lambda **kw: retries)

    def read():
        return lcd._check_tail("E12", rows, Frame(), ocr, lambda: 10, lambda crop: crop)

    rows[352][0]["ocr"][-1] = ("E121", 0.96)
    assert read() == "E12"
    retries[:] = [SimpleNamespace(json={"res": {"rec_text": "E121", "rec_score": 0.97}})] * 4
    assert not read()
    rows[448][0]["ocr"][-1] = ("E121", 0.89)
    assert read() == "E121"
    retries[-1] = SimpleNamespace(json={"res": {"rec_text": "E12", "rec_score": 0.999}})
    assert not read()
    image = Image.new("RGB", (128, 128), "white")
    monkeypatch.setattr(lcd, "_blurry", lambda im: False)
    held = lcd.read_panel(None, image, None, lambda: 10, lambda *args: (read(), rows))
    assert held["error_code"] is None and held["guidance"]["reason"] == "UNREADABLE"
    rows.update({i: [block("E12")] for i in (352, 448, 544, 640, 768)})
    retries[:] = [SimpleNamespace(json={"res": {"rec_text": "E121", "rec_score": 0.98}})] * 10
    assert read() == "E121"
    retries[7] = SimpleNamespace(json={"res": {"rec_text": "E12", "rec_score": 0.99}})
    assert not read()
    retries.pop()
    assert not read()


def test_printed_controller_retry_needs_exact_dual_read_and_matching_maker(monkeypatch):
    from app.intake.optics import value_span

    tag = {"complete": True, "score": 0.995, "bbox": (0.1, 0.2, 0.4, 0.3)}
    tokens = [dict(tag, text="NAVIEN"), dict(tag, text="NR-63S")]
    vision = SimpleNamespace(_ocr_tokens=lambda *_: tokens)
    seen = "NR-63S"
    monkeypatch.setattr(value_span, "recognize_two_views", lambda *a, **k: (seen, 0.99))

    def read(maker=None):
        return lcd._printed_model(
            vision, Image.new("RGB", (400, 500)), object(), (0, 0, 1, 1), maker
        )

    assert read() == "NR-63S"
    assert read("KITURAMI") is None
    tokens.append(dict(tag, text="NR-25S"))
    assert read() is None
    tokens.pop()
    seen = "NR-635"
    assert read() is None
    tokens[1]["text"] = seen
    assert read() is None
    tokens[0]["text"] = "KITURAMI"
    tokens[1]["text"] = seen = "CTR-5700"
    assert read() is None


def test_dim_controller_needs_original_confirmation_and_time(monkeypatch):
    panel = {"class": "boiler_controller", "score": 0.98, "bbox": (0, 0, 1, 1)}
    original = Image.new("RGB", (128, 128), "black")
    labels = [dict(text="NR-63S", score=0.99, bbox=(0.2, 0.5, 0.4, 0.6), complete=True)]
    vision = SimpleNamespace(
        controller=SimpleNamespace(predict=lambda **k: [None]),
        _detections=lambda *_: [panel],
        _ocr_tokens=lambda *_: labels,
    )
    rows = {i: [block("E001")] for i in (352, 448)}
    monkeypatch.setattr(lcd, "_blurry", lambda _: False)

    def result(check, seconds=14):
        monkeypatch.setattr(
            lcd, "_printed_model", lambda _, im, *a: check if im is original else None
        )
        return lcd.read_panel(
            vision,
            original.copy(),
            object(),
            lambda: seconds,
            lambda *_: ("E001", rows),
            original=original,
        )

    assert result("NR-63S")["controller_model"] == "NR-63S"
    assert result("NR-60D")["controller_model"] is None
    assert result(None)["controller_model"] is None
    assert result("NR-63S", 5)["controller_model"] is None
    assert result(None)["error_code"] == "E001"


def test_temperature_printed_inspection_and_blurred_code_are_not_faults(monkeypatch):
    panel = {"class": "boiler_controller", "score": 0.98, "bbox": (0, 0, 1, 1)}
    image = Image.new("RGB", (128, 128), "white")
    labels = [
        {"text": t, "complete": True, "score": 0.999, "bbox": (0.4, 0.6, 0.6, 0.7)}
        for t in ("점검", "NR-20E")
    ]
    vision = SimpleNamespace(
        controller=SimpleNamespace(predict=lambda **kwargs: [None]),
        _detections=lambda *args: [panel],
        _ocr_tokens=lambda *args: labels,
    )

    def result(word):
        reads = {i: [block(word)] for i in (352, 448)}
        return lcd.read_panel(vision, image, None, lambda: 20, lambda *args: (word, reads))

    monkeypatch.setattr(lcd, "_blurry", lambda im: False)
    assert result("21")["error_code"] is None
    assert result("21")["controller_model"] == "NR-20E"
    assert result("03")["error_code"] is None
    assert result("ER21")["error_code"] == "21"
    assert result("E001")["error_code"] == "E001"
    clipped = {i: [block("E10", (0.2, 0.2, 1, 0.4))] for i in (352, 448)}
    held = lcd.read_panel(vision, image, None, lambda: 20, lambda *args: ("E10", clipped))
    assert held["error_code"] is None and held["guidance"]["reason"] == "UNREADABLE"
    monkeypatch.setattr(lcd, "_blurry", lambda im: True)
    held = result("E10")
    assert held["error_code"] is None and held["guidance"]["reason"] == "BLUR_LIKELY"
    panel["class"] = "hvac"
    assert result("E001") is None


def test_neighbor_requires_one_isolated_controller_and_a_matching_reread(monkeypatch):
    image = Image.new("RGB", (320, 180), "gray")
    panel = {"class": "boiler_controller", "bbox": (0.1, 0.1, 0.6, 0.9), "score": 0.85}
    other = {"class": "boiler_body", "bbox": (0.7, 0, 1, 1)}
    vision = SimpleNamespace(
        controller=SimpleNamespace(predict=lambda **kwargs: [None]),
        _detections=lambda *args: [other, panel],
        _ocr_tokens=lambda *args: [],
    )
    monkeypatch.setattr(lcd, "_blurry", lambda _: False)
    reads = {i: [block("Er95")] for i in (352, 448)}

    def read(again):
        def scan(scene, remaining):
            return ("ER95" if scene is image else again), reads

        return lcd.read_panel(vision, image, None, lambda: 15, scan)

    assert read("ER95")["error_code"] == "95"
    assert read("ER35") is None
    other["class"] = "boiler_controller"
    reads[544] = [block("Er35", (0.75, 0.2, 0.9, 0.3))]
    assert read("ER95") is None
    del reads[544]
    other.update({"class": "boiler_body", "bbox": (0.4, 0, 1, 1)})
    assert read("ER95") is None


def test_dim_split_needs_two_full_reads_on_the_same_display(monkeypatch):
    image = Image.new("RGB", (480, 320), "gray")
    panel = {"class": "boiler_controller", "score": 0.97, "bbox": (0, 0, 1, 1)}
    screen = {"class": "display", "score": 0.88, "bbox": (0.1, 0.1, 0.8, 0.4)}
    vision = SimpleNamespace(
        controller=SimpleNamespace(predict=lambda **kwargs: [None]),
        _detections=lambda *args: [panel],
        _display_detections=lambda *args: [screen],
        _ocr_tokens=lambda *args: [],
    )
    monkeypatch.setattr(lcd, "_blurry", lambda _: False)
    digits = block("15", (0.5, 0.2, 0.65, 0.3))

    def read(other):
        scans = iter(
            [("15", [digits]), ("E515", [block("E5"), digits]), (other, [block(other), digits])]
        )

        def scan(*args):
            word, boxes = next(scans)
            return word, {352: boxes, 448: boxes}

        return lcd.read_panel(
            vision, image, None, lambda: 15, scan, object(), original=image.copy()
        )

    assert read("E515")["error_code"] == "E515"
    assert read("E315")["error_code"] is None
    screen["bbox"] = (0.45, 0.1, 0.8, 0.4)
    assert read("E515")["error_code"] is None


def test_faint_er_tail_rejects_disagreement_or_temperature(monkeypatch):
    image = Image.new("RGB", (320, 240), "gray")
    panel = {"class": "boiler_controller", "score": 0.95, "bbox": (0.1, 0.1, 0.8, 0.8)}
    labels = []
    vision = SimpleNamespace(
        controller=SimpleNamespace(predict=lambda **kwargs: [None]),
        _detections=lambda *args: [panel],
        _ocr_tokens=lambda *args: labels,
    )
    monkeypatch.setattr(lcd, "_blurry", lambda _: False)
    weak = dict(block("Er0"), ocr=[("Er0", 0.99), ("Er0", 0.98), ("Er01", 0.97)])
    reads = {352: [weak], 448: [weak]}

    def read(last):
        words = iter(["", "ER01", last])
        return lcd.read_panel(vision, image, None, lambda: 15, lambda *_: (next(words), reads))

    assert read("ER01")["error_code"] == "01"
    assert read("ER07") is None
    labels.append(
        {"text": "현재온도", "score": 0.99, "complete": True, "bbox": (0.24, 0.18, 0.3, 0.23)}
    )
    assert read("ER01")["error_code"] is None
