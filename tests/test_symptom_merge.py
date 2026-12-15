"""12/15: 대화에서 말한 여러 증상을 하나의 증상 값으로 합친다."""

import pytest

from app.intake.symptom_rules import (
    asked_symptom_change,
    merge_symptoms,
    symptom_change_question,
    symptom_summary,
    symptoms_contradict,
)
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
        # 고장 부위 밖의 설명은 고객 표현 그대로 남긴다
        (
            ["난방이 안 돼요. 배관에서 물이 뚝뚝 떨어져요", "온수도 안 나와요"],
            "난방 및 온수 안 됨, 배관에서 물이 뚝뚝 떨어져요",
        ),
        (
            ["난방이 안 돼요. 배관에서 물이 뚝뚝 떨어져요", "난방이 안 돼요"],
            "난방이 안 돼요, 배관에서 물이 뚝뚝 떨어져요",
        ),
        (
            ["난방이 안 돼요", "온수도 안 나와요, 그리고 소음도 나요"],
            "난방 및 온수 안 됨, 소음도 나요",
        ),
        # 한 문장에서 나눌 수 없으면 그 문장을 통째로 남긴다
        (
            ["난방이 안 되고 물이 새요", "온수도 안 나와요"],
            "난방 및 온수 안 됨, 난방이 안 되고 물이 새요",
        ),
        (["온수는 잘 나오는데 난방이 안 돼요"], "온수는 잘 나오는데 난방이 안 돼요"),
        # 주제 셋을 합친 값도 다시 읽어 같은 설명을 겹쳐 붙이지 않는다
        (
            ["난방, 온수 및 전원 안 됨, 소음이 나요", "소음이 나요"],
            "난방, 온수 및 전원 안 됨, 소음이 나요",
        ),
        (
            ["난방, 온수 및 전원 안 됨, 소음이 나요", "소음이 나요", "소음이 나요"],
            "난방, 온수 및 전원 안 됨, 소음이 나요",
        ),
        (["난방, 온수 및 전원 안 됨", "온수가 안 나와요"], "난방, 온수 및 전원 안 됨"),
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
        # 이/가로 말을 바꿔도 정정으로 본다
        (["난방이 안 돼요", "난방이 잘 돼요. 온수가 안 나와요"], True),
        (["온수가 안 나와요", "온수가 잘 나와요. 난방이 안 돼요"], True),
        # '나오지 않아요'·'되지 않아요'는 정상이 아니다
        (["온수가 안 나와요", "온수는 나오지 않아요. 난방도 안 돼요"], False),
        (["온수가 안 나와요", "온수가 나오지 않고 난방도 되지 않아요"], False),
        (["전원이 안 켜져요", "화면이 켜지지 않아요"], False),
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


@pytest.mark.parametrize(
    ("value", "summary"),
    [
        ("난방이 안 돼요", "난방 안 됨"),
        ("난방은 잘 돼요. 온수가 안 나와요", "온수 안 됨"),
        ("난방도 안 되고 온수도 안 나와요", "난방 및 온수 안 됨"),
        ("전원이 안 켜져요", "전원 안 됨"),
        ("소음이 나요.", "소음이 나요"),
    ],
)
def test_symptom_summary(value, summary):
    assert symptom_summary(value) == summary


def test_change_question_round_trip():
    question = symptom_change_question("난방 안 됨", "온수 안 됨")
    assert "증상: 난방 안 됨 → 온수 안 됨" in question.splitlines()
    assert asked_symptom_change(question) == "온수 안 됨"
    assert asked_symptom_change("난방 안 됨 → 온수 안 됨") is None


def test_changed_symptom_is_shown_as_before_and_after():
    result = run(
        confirmed_heating("난방이 잘 돼요. 온수가 안 나와요"),
        FakeProvider(text_facts=[{**symptom(), "value": "온수가 안 나와요"}]),
    )
    assert [c.fieldKey for c in result.conflicts] == ["symptom"]
    assert result.nextAction.action == "ASK_MORE_INFO"
    assert "증상: 난방 안 됨 → 온수 안 됨" in result.reply.content.splitlines()


def after_change_question(answer):
    request = confirmed_heating("난방은 잘 돼요. 온수가 안 나와요")
    data = request.model_dump(mode="json")
    data["messages"] += [
        {
            "messageId": 901,
            "sender": "AI",
            "content": symptom_change_question("난방 안 됨", "온수 안 됨"),
            "createdAt": "2026-12-15T10:01:10+09:00",
        },
        {
            "messageId": 902,
            "sender": "CUSTOMER",
            "content": answer,
            "createdAt": "2026-12-15T10:02:00+09:00",
        },
    ]
    return type(request).model_validate(data)


@pytest.mark.parametrize("answer", ["네", "네 맞아요", "ㅇㅇ"])
def test_yes_confirms_the_changed_symptom(answer):
    # '네' 턴에서도 추출기가 앞 대화의 값을 다시 내놓아 충돌이 생길 수 있다
    result = run(
        after_change_question(answer),
        FakeProvider(text_facts=[{**symptom(), "value": "온수가 안 나와요"}]),
    )
    assert result.conflicts == []
    assert [(f.fieldKey, f.value, f.status, f.evidence.messageId) for f in result.facts] == [
        ("symptom", "온수 안 됨", "CONFIRMED", 902)
    ]
    assert result.nextAction.targetFieldKeys != ["symptom"]


def test_other_answer_does_not_confirm_the_change():
    result = run(
        after_change_question("네?"),
        FakeProvider(text_facts=[{**symptom(), "value": "온수가 안 나와요"}]),
    )
    assert all(f.value != "온수 안 됨" for f in result.facts)
