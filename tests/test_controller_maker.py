import pytest

from app.intake import photo_vision
from app.intake.optics.reader import PhotoReader
from app.intake.optics.scope_output import install_scope_output


@pytest.mark.parametrize(
    ("controller_model", "maker"),
    [
        ("NR-40S", "KD_NAVIEN"),
        ("NR-60DS", "KD_NAVIEN"),
        ("nr 25s", "KD_NAVIEN"),
        ("CTR-5700plus", "KITURAMI"),
        ("CTR-7700", "KITURAMI"),
        ("NCTR-70", "KITURAMI"),
        ("DCR-21B", "DAESUNG"),
        ("DR-240N", "DAESUNG"),
        ("DSR-225E", "DAESUNG"),
        ("RC-610N", None),
        ("NRX", None),
        ("XNR-40S", None),
        (None, None),
    ],
)
def test_controller_maker_from_model_prefix(controller_model, maker):
    assert photo_vision.controller_maker(controller_model) == maker


def _fields(result):
    vision = PhotoReader()
    install_scope_output(vision)
    understanding = vision.photo_observations(result, 7)
    return {o.fieldKey: o for o in understanding.observations}


def test_unread_logo_is_filled_from_controller_model():
    # NR-40S 조절기 사진: 오류코드·모델명은 읽었지만 NAVIEN 로고는 못 읽은 경우
    fields = _fields(
        dict(
            photo_type="CONTROLLER",
            manufacturer=None,
            controller_model="NR-40S",
            error_code="E003",
        )
    )
    assert fields["manufacturer"].value == "경동나비엔"
    assert fields["manufacturer"].unconfirmedReason is None
    assert fields["manufacturer"].evidence.photoId == 7
    assert fields["controller_model"].value == "NR-40S"
    assert fields["error_code"].value == "E003"


def test_read_logo_wins_and_unknown_model_stays_unconfirmed():
    fields = _fields(
        dict(
            photo_type="CONTROLLER",
            manufacturer="RINNAI",
            controller_model="NR-40S",
            error_code=None,
        )
    )
    assert fields["manufacturer"].value == "린나이"

    fields = _fields(
        dict(
            photo_type="CONTROLLER", manufacturer=None, controller_model="RC-610N", error_code=None
        )
    )
    assert fields["manufacturer"].value is None
    assert fields["manufacturer"].unconfirmedReason == "PHOTO_UNREADABLE"


def test_body_photo_is_not_guessed_from_controller_names():
    fields = _fields(dict(photo_type="BODY", manufacturer=None, model="NR-40S", error_code=None))
    assert fields["manufacturer"].value is None
