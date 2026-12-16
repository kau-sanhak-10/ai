"""3사 15모델 설명서 표로 오류코드·증상 안내: 연락 안내는 '사장님께 문의하세요.'로 통일."""

import csv
import re
from pathlib import Path

import pytest

from app.intake.contracts import PhotoGuidance
from app.intake.graph import GUIDE_ALREADY_SENT_REPLY
from app.intake.manual_guide import (
    ASK_OWNER,
    ask_owner_text,
    error_code_guide,
    model_key,
    normalize_code,
    symptom_guide,
    without_sent,
)
from tests.test_intake_graph import FakeProvider, payload, run

TABLE_DIR = Path(__file__).parents[1] / "app" / "intake" / "manual_guide"
CONTACT_WORDS = re.compile(r"서비스센터|고객상담센터|A/?S|1588-|시공업자|시공업체|시공자|대리점")


def field(key, value):
    return {"fieldKey": key, "value": value, "source": "CUSTOMER", "status": "CONFIRMED"}


def rows(name):
    with (TABLE_DIR / name).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


@pytest.mark.parametrize(
    ("code", "key"),
    [("E003", "3"), ("03", "3"), ("E3", "3"), ("Er 03", "3"), ("E6 46", "646"), ("a5", "A5")],
)
def test_codes_on_screen_and_in_manual_share_a_key(code, key):
    assert normalize_code(code) == key


@pytest.mark.parametrize(
    ("model", "manufacturer", "no"),
    [
        ("NCB353-22K", "KD_NAVIEN", "N1"),
        ("나비엔 NCB353", None, "N1"),
        ("NGB554-16K", "경동나비엔", "N5"),
        ("트윈알파에코L11-20HFN", "귀뚜라미", "K2"),
        ("거꾸로ECO콘덴싱 L20-15HFN", None, "K3"),
        ("거꾸로 NEW 콘덴싱 P10-14HW", None, "K1"),
        ("트윈알파-16H", None, "K4"),
        ("거꾸로 In-20HS", None, "K5"),
        ("DNC1-18D FO", "DAESUNG", "D2"),
        ("DNC2-22D FO", "대성쎌틱", "D3"),
        ("SSP N-20S FO", None, "D4"),
        ("DQC-22N", None, "D5"),
        ("DNB-20S", None, "D1"),
    ],
)
def test_fifteen_models_find_their_manual(model, manufacturer, no):
    assert model_key(model, manufacturer) == no


@pytest.mark.parametrize(
    ("model", "manufacturer"),
    [("NCB353", "KITURAMI"), ("트윈알파 eco E11", None), ("NCB700", None), (None, None)],
)
def test_other_models_or_makers_get_no_guide(model, manufacturer):
    assert model_key(model, manufacturer) is None
    assert error_code_guide(manufacturer, model, "E003") is None


def test_every_table_row_reads_without_service_center_contacts():
    """모든 행의 뜻·조치를 고객 문장으로 바꾸면 연락처 안내가 남지 않는다."""
    for row in rows("error_codes.csv"):
        guide = error_code_guide(None, row["model"], row["error_code"])
        assert guide is not None, row
        assert not CONTACT_WORDS.search(guide.text), guide.text
        assert guide.text.endswith(ASK_OWNER)
    for row in rows("symptoms.csv"):
        for col in ("check", "self_action"):
            assert not CONTACT_WORDS.search(ask_owner_text(row[col])), row[col]


def test_navien_keeps_customer_steps_then_asks_owner():
    guide = error_code_guide("KD_NAVIEN", "NCB353-22K", "03")
    assert guide is not None
    assert guide.text.startswith("설명서를 보면 03 표시는 '불착화' 오류예요.")
    assert "- LPG인 경우 가스가 없으면 새것으로 교환해 주세요." in guide.text
    assert "- 보일러가 계속 가동되지 않을 경우 사장님께 문의하세요." in guide.text
    assert "서비스센터" not in guide.text


def test_code_without_customer_step_just_asks_owner():
    guide = error_code_guide("DAESUNG", "DNC2-22D FO", "A6")
    assert guide is not None
    assert guide.text == f"설명서를 보면 A6 표시는 '점화 불량' 오류예요.\n{ASK_OWNER}"


def test_contact_only_step_is_not_listed_as_a_step():
    guide = error_code_guide("KITURAMI", "P10-14HW", "E6 46")
    assert guide is not None
    assert "먼저 이렇게 해 보세요" not in guide.text
    assert guide.text.endswith(f"\n{ASK_OWNER}")


@pytest.mark.parametrize(
    ("maker", "model", "code", "names"),
    [
        ("KITURAMI", "트윈알파-16H", "34", ("직수 센서 이상", "안전차단")),
        ("DAESUNG", "SSP N-20S FO", "A5", ("헛불 스위치 단선", "난방수 부족")),
        ("KD_NAVIEN", "NGB554", "E302", ("저수압 이상(밀폐식)", "저수압(대기 차단식 모델)")),
    ],
)
def test_manuals_that_disagree_show_both_names(maker, model, code, names):
    guide = error_code_guide(maker, model, code)
    assert guide is not None
    quoted = " 또는 ".join(f"'{n}'" for n in names)
    assert guide.text.startswith(f"설명서를 보면 {code} 표시는 {quoted}일 가능성이 있어요.")


def test_on_off_is_not_split_into_two_steps():
    guide = error_code_guide("DAESUNG", "DNB-20S FO", "A6")
    assert guide is not None
    assert "- 보일러 전원 ON/OFF 시에도 에러가 해제되지 않으면 사장님께 문의하세요." in guide.text


def test_unknown_code_for_known_model_gets_no_guide():
    assert error_code_guide("KD_NAVIEN", "NCB353", "E999") is None


def test_symptom_lists_customer_checks_and_asks_owner_for_the_rest():
    guide = symptom_guide("KD_NAVIEN", "NCB353", "난방이 안 돼요")
    assert guide is not None
    assert guide.text.startswith("설명서의 '난방이 되지 않아요' 항목에서 먼저 확인해 보세요.")
    assert "- 각방밸브가 잠겨져 있지 않은가요? → 각방밸브를 열어 주세요." in guide.text
    assert "- 난방배관 막힘 외 기타 → 사장님께 문의하세요." in guide.text
    assert "서비스센터" not in guide.text


def test_heating_symptom_does_not_pull_in_power_or_start_items():
    guide = symptom_guide("DAESUNG", "DNC2-22D", "난방이 작동 안 해요")
    assert guide is not None
    assert "'방이 뜨겁지 않다'" in guide.text
    assert "'점화가 되지 않는다'" not in guide.text


def test_unrelated_symptom_gets_no_guide():
    assert symptom_guide("KITURAMI", "P10-14HW", "이상한 냄새가 나요") is None


def test_chat_reply_tells_symptom_and_fix_before_next_step():
    req = payload(
        fields=[
            field("symptom", "난방이 안 돼요"),
            field("manufacturer", "KD_NAVIEN"),
            field("model", "NCB353-22K"),
            field("error_code", "E003"),
        ]
    )
    result = run(req, FakeProvider())
    assert result.nextAction.action == "CHECK_SCHEDULE"
    assert result.reply.content.startswith("설명서를 보면 E003 표시는 '불착화' 오류예요.")
    assert "보일러가 계속 가동되지 않을 경우 사장님께 문의하세요." in result.reply.content
    assert "방문정보 입력 화면" in result.reply.content
    [interp] = result.interpretations
    assert interp.kind == "ERROR_CODE_TABLE"
    assert interp.reference["sources"] == "NCB353_user_manual_REV02_231129.pdf p.28"


def test_chat_reply_uses_symptom_table_when_no_error_code():
    req = payload(
        fields=[field("symptom", "난방이 안 돼요"), field("model", "DNC2-22D FO")],
    )
    result = run(req, FakeProvider())
    assert result.reply.content.startswith("설명서의 '방이 뜨겁지 않다' 항목에서")


def test_guide_already_sent_is_not_repeated():
    guide = error_code_guide("KD_NAVIEN", "NCB353-22K", "E003")
    assert guide is not None
    req = payload(
        fields=[
            field("symptom", "난방이 안 돼요"),
            field("model", "NCB353-22K"),
            field("error_code", "E003"),
        ],
        messages=[
            {
                "messageId": 1,
                "sender": "AI",
                "content": f"{guide.text}\n\n다음 질문",
                "createdAt": "2026-12-15T10:00:00+09:00",
            },
            {
                "messageId": 2,
                "sender": "CUSTOMER",
                "content": "해봤는데 그대로예요",
                "createdAt": "2026-12-15T10:01:00+09:00",
            },
        ],
    )
    result = run(req, FakeProvider())
    assert "불착화" not in result.reply.content
    assert result.interpretations == []


def test_no_guide_without_model():
    req = payload(fields=[field("symptom", "난방이 안 돼요"), field("error_code", "E003")])
    result = run(req, FakeProvider())
    assert "설명서" not in result.reply.content
    assert result.interpretations == []


def test_exhaust_smell_is_kept_but_gas_smell_is_left_to_safety_reply():
    exhaust = symptom_guide("KD_NAVIEN", "NCB353", "배기가스 냄새가 나요")
    assert exhaust is not None
    assert "'배기가스 냄새가 나요'" in exhaust.text
    assert symptom_guide("KD_NAVIEN", "NCB353", "가스 냄새가 나요") is None


def navien_e003(**extra):
    return payload(
        fields=[
            field("symptom", "난방이 안 돼요"),
            field("manufacturer", "KD_NAVIEN"),
            field("model", "NCB353-22K"),
            field("error_code", "E003"),
        ],
        **extra,
    )


def test_no_guide_while_safety_issue_remains():
    # 가스 안내 뒤 고객이 가스 말을 안 해도 safetyFlag는 남는다. 재가동 안내를 붙이지 않는다.
    req = navien_e003().model_copy(update={"safetyFlag": True})
    result = run(req, FakeProvider())
    assert "설명서" not in result.reply.content
    assert result.interpretations == []


def test_no_guide_for_work_the_business_does_not_offer():
    req = navien_e003(business={"activeWorkCategories": ["INSPECTION"], "autoBookingEnabled": True})
    result = run(req, FakeProvider(work_category="REPAIR"))
    assert "설명서" not in result.reply.content
    assert result.interpretations == []


def test_unknown_code_does_not_fall_back_to_symptom_guide():
    req = payload(
        fields=[
            field("symptom", "난방이 안 돼요"),
            field("manufacturer", "KD_NAVIEN"),
            field("model", "NCB353-22K"),
            field("error_code", "E999"),
        ]
    )
    result = run(req, FakeProvider())
    assert "설명서" not in result.reply.content
    assert result.interpretations == []


def test_same_code_written_differently_is_not_repeated():
    sent = error_code_guide("KD_NAVIEN", "NCB353-22K", "E003")
    again = error_code_guide("KD_NAVIEN", "NCB353-22K", "03")
    assert sent is not None and again is not None
    assert sent.text != again.text
    assert without_sent(again, [f"{sent.text}\n\n다음 질문"]) is None


def test_new_symptom_item_is_added_after_an_earlier_guide():
    heating = symptom_guide("KD_NAVIEN", "NCB353", "난방이 안 돼요")
    both = symptom_guide("KD_NAVIEN", "NCB353", "난방이 안 되고 소음이 나요")
    assert heating is not None and both is not None
    first = heating.text.split("\n", 1)[0]
    # 첫 줄이 같아도 새로 해당하는 소음 항목은 버리지 않는다
    assert both.text.startswith(first)
    rest = without_sent(both, [heating.text])
    assert rest is not None
    assert first not in rest.text
    assert "소음" in rest.text
    assert rest.text.endswith(ASK_OWNER)
    assert without_sent(both, [heating.text, rest.text]) is None


@pytest.mark.parametrize("model", ["거꾸로 In-20HS", "트윈알파-16H"])
def test_power_failure_does_not_pull_in_powered_heating_rows(model):
    guide = symptom_guide("KITURAMI", model, "전원이 안 켜져요")
    assert guide is not None
    assert "순환펌프" not in guide.text
    assert "전원이 들어와 있는데도" not in guide.text
    heating = symptom_guide("KITURAMI", model, "난방이 안 돼요")
    assert heating is not None
    assert "순환펌프" in heating.text


def _messages(*pairs):
    return [
        {
            "messageId": i,
            "sender": sender,
            "content": content,
            "createdAt": f"2026-12-15T10:0{i}:00+09:00",
        }
        for i, (sender, content) in enumerate(pairs, start=1)
    ]


def test_side_question_after_guide_says_it_was_already_explained():
    guide = error_code_guide("KD_NAVIEN", "NCB353-22K", "E003")
    assert guide is not None
    req = navien_e003(
        messages=_messages(
            ("AI", f"{guide.text}\n\n다음 질문"), ("CUSTOMER", "E003 무슨 뜻이에요?")
        )
    )
    result = run(req, FakeProvider())
    assert result.nextAction.action == "ANSWER_SIDE_QUESTION"
    assert result.reply.content == GUIDE_ALREADY_SENT_REPLY
    assert "근거가 없어" not in result.reply.content
    assert result.interpretations == []


def test_side_question_without_manual_still_says_no_evidence():
    req = payload(
        fields=[field("symptom", "난방이 안 돼요"), field("error_code", "E003")],
        messages=_messages(("CUSTOMER", "E003 무슨 뜻이에요?")),
    )
    result = run(req, FakeProvider())
    assert result.nextAction.action == "ANSWER_SIDE_QUESTION"
    assert "근거가 없어" in result.reply.content


class BlurryDisplay(FakeProvider):
    def analyze_image(self, photo):
        result = super().analyze_image(photo)
        result.photoGuidance = PhotoGuidance(
            photoId=photo.photoId, target="DISPLAY", reason="UNREADABLE"
        )
        return result


@pytest.mark.parametrize("saved_code", [True, False])
def test_unreadable_display_does_not_answer_from_old_code_or_symptom(saved_code):
    req = navien_e003(
        messages=_messages(("CUSTOMER", ""), ("CUSTOMER", "사진에 나온 오류코드가 무슨 뜻인가요?")),
        photos=[{"photoId": 44, "messageId": 1, "imageUrl": "https://example.org/photo"}],
    )
    if not saved_code:
        req.fields.pop()
    result = run(req, BlurryDisplay())
    assert result.nextAction.action == "ANSWER_SIDE_QUESTION"
    assert "오류코드를 확인하지 못했어요" in result.reply.content
    assert result.interpretations == []
    assert not any(f.fieldKey == "error_code" for f in result.facts)


def test_photo_followed_by_text_keeps_feedback_until_an_answer():
    req = navien_e003(
        messages=_messages(("CUSTOMER", ""), ("CUSTOMER", "난방이 안 돼요")),
        photos=[{"photoId": 44, "messageId": 1, "imageUrl": "https://example.org/photo"}],
    )
    result = run(req, BlurryDisplay())
    assert "조절기 표시창" in result.reply.content
    assert result.interpretations == []
    req = navien_e003(
        messages=_messages(
            ("CUSTOMER", ""), ("AI", result.reply.content), ("CUSTOMER", "E003 무슨 뜻이에요?")
        ),
        photos=req.photos,
    )
    assert "불착화" in run(req, BlurryDisplay()).reply.content


def test_new_confirmed_code_overrides_missing_detail_on_display():
    req = navien_e003(
        messages=_messages(("CUSTOMER", "E003 무슨 뜻이에요?")),
        photos=[{"photoId": 44, "messageId": 1, "imageUrl": "https://example.org/photo"}],
    )
    code = {
        "fieldKey": "error_code",
        "value": "E003",
        "source": "CUSTOMER",
        "evidence": {"messageId": 1},
    }
    assert "불착화" in run(req, BlurryDisplay(text_facts=[code])).reply.content


def test_matching_photo_code_is_shown_even_when_already_saved():
    req = navien_e003(
        messages=_messages(("CUSTOMER", ""), ("CUSTOMER", "수리 부탁해요")),
        photos=[{"photoId": 44, "messageId": 1, "imageUrl": "https://example.org/photo"}],
    )
    req.fields[-1].value = "e003"
    code = {
        "fieldKey": "error_code",
        "value": "E003",
        "source": "PHOTO",
        "evidence": {"photoId": 44},
    }
    result = run(req, FakeProvider(image_facts=[code, code]))
    assert result.reply.content.count("오류코드: E003") == 1
    assert "사진에서 읽은 정보가 없어요" not in result.reply.content
    assert not any(f.fieldKey == "error_code" for f in result.facts)


def test_failed_photo_does_not_get_an_old_explanation():
    req = navien_e003(
        messages=_messages(("CUSTOMER", "이 사진에 나온 숫자가 무슨 뜻인가요?")),
        photos=[{"photoId": 44, "messageId": 1, "imageUrl": "https://example.org/photo"}],
    )
    result = run(req, FakeProvider())
    assert "오류코드를 확인하지 못했어요" in result.reply.content
    assert not result.interpretations


def test_conflicting_photo_is_not_described_as_empty():
    req = navien_e003(
        messages=_messages(("CUSTOMER", "수리 부탁해요")),
        photos=[{"photoId": 44, "messageId": 1, "imageUrl": "https://example.org/photo"}],
    )
    code = {
        "fieldKey": "error_code",
        "value": "E110",
        "source": "PHOTO",
        "evidence": {"photoId": 44},
    }
    result = run(req, FakeProvider(image_facts=[code]))
    assert result.conflicts and not result.interpretations
    assert "오류코드가 서로 달라요" in result.reply.content
    assert "읽은 정보가 없어요" not in result.reply.content


def test_removed_section_drops_its_manual_source():
    power = symptom_guide("KITURAMI", "트윈알파-16H", "전원이 안 켜져요")
    both = symptom_guide("KITURAMI", "트윈알파-16H", "전원이 안 켜지고 난방도 안 돼요")
    assert power is not None and both is not None
    assert {r.sourceFile for r in both.references} == {"twinalpha.pdf", "twinalpha-N.pdf"}
    rest = without_sent(both, [power.text])
    assert rest is not None
    assert [(r.sourceFile, r.printedPage) for r in rest.references] == [("twinalpha.pdf", "28")]
    # 뺀 묶음이 없으면 근거도 그대로
    assert without_sent(both, []) is both


@pytest.mark.parametrize(
    ("symptom", "expected"),
    [
        ("온수는 잘 나오는데 난방이 안 돼요", ["난방"]),
        ("난방이랑 온수 둘 다 안 돼요", ["난방", "온수"]),
        ("가동 중 소음이 나요", ["소음"]),
        ("보일러가 작동을 안 해요", ["가동"]),
    ],
)
def test_only_failing_parts_get_guides(symptom, expected):
    guide = symptom_guide("KD_NAVIEN", "NCB353", symptom)
    assert guide is not None
    heads = [section[0] for section in guide.sections]
    words = {"난방": "난방", "온수": "온수", "소음": "소음", "가동": "가동"}
    assert [w for w in words if any(words[w] in h for h in heads)] == expected
