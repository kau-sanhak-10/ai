"""12/15: 대화에서 말한 여러 증상을 하나의 증상 값으로 합친다."""

import pytest

from app.intake.symptom_rules import merge_symptoms, symptoms_contradict
from tests.test_intake_graph import FakeProvider, payload, run, symptom


@pytest.mark.parametrize(
    ("values", "merged"),
    [
        (["난방이 안 돼요"], "난방이 안 돼요"),
        (["난방이 안 돼요", "온수가 안 나와요"], "난방 및 온수 안 됨"),
        (["온수가 안 나와요", "난방이 안 돼요"], "난방 및 온수 안 됨"),
        (["난방도 안 되고 온수도 안 나와요"], "난방 및 온수 안 됨"),
        (["방바닥이 차가워요", "온수가 미지근해요"], "난방 및 온수 안 됨"),
        (["난방 및 온수 안 됨", "온수가 안 나와요"], "난방 및 온수 안 됨"),
        (["난방 및 온수 안 됨", "전원이 안 켜져요"], "난방, 온수 및 전원 안 됨"),
        (["난방 및 온수 안 됨", "소음이 나요"], "난방 및 온수 안 됨, 소음이 나요"),
        (["난방이 안 돼요", "물이 새요"], "난방이 안 돼요, 물이 새요"),
        (["방이 안 따뜻해요", "난방이 안 돼요"], "난방이 안 돼요"),
    ],
)
def test_merge_symptoms(values, merged):
    assert merge_symptoms(values) == merged


@pytest.mark.parametrize(
    ("values", "contradict"),
    [
        (["온수가 안 나와요", "온수는 나오고 난방이 안 돼요"], True),
        (["난방이 안 돼요", "난방은 잘 돼요. 온수가 안 나와요"], True),
        (["난방이 안 돼요", "온수도 안 나와요"], False),
        (["보일러가 켜지는데 온수가 안 나와요", "난방도 안 돼요"], False),
    ],
)
def test_symptoms_contradict(values, contradict):
    assert symptoms_contradict(values) is contradict


def confirmed_heating(content):
    return payload(
        fields=[
            {
                "fieldKey": "symptom",
                "value": "난방이 안 돼요",
                "source": "CUSTOMER",
                "status": "CONFIRMED",
                "messageId": 899,
            }
        ],
        messages=[
            {
                "messageId": 899,
                "sender": "CUSTOMER",
                "content": "난방이 안 돼요",
                "createdAt": "2026-12-15T10:00:00+09:00",
            },
            {
                "messageId": 900,
                "sender": "CUSTOMER",
                "content": content,
                "createdAt": "2026-12-15T10:01:00+09:00",
            },
        ],
    )


def test_second_symptom_in_new_message_is_added():
    result = run(
        confirmed_heating("수리요, 온수도 안 나와요"),
        FakeProvider(text_facts=[{**symptom(), "value": "온수도 안 나와요"}]),
    )
    assert result.conflicts == []
    assert [(f.value, f.status, f.evidence.messageId) for f in result.facts] == [
        ("난방 및 온수 안 됨", "CONFIRMED", 900)
    ]


def test_message_that_reverses_previous_symptom_is_still_confirmed_again():
    result = run(
        confirmed_heating("난방은 잘 돼요. 온수가 안 나와요"),
        FakeProvider(text_facts=[{**symptom(), "value": "온수가 안 나와요"}]),
    )
    assert [c.fieldKey for c in result.conflicts] == ["symptom"]
    assert result.nextAction.action == "ASK_MORE_INFO"
