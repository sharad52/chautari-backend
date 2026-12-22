import time
import uuid

from app.core.ids import is_uuid7, new_id, uuid7_timestamp_ms


def test_new_id_is_version_7_with_rfc_variant() -> None:
    value = new_id()
    assert value.version == 7
    assert value.variant == uuid.RFC_4122
    assert is_uuid7(value)
    assert is_uuid7(str(value))


def test_new_id_embeds_the_current_time() -> None:
    before = time.time_ns() // 1_000_000
    value = new_id()
    after = time.time_ns() // 1_000_000
    # The counter may roll into the next millisecond, so allow one ms of slack.
    assert before <= uuid7_timestamp_ms(value) <= after + 1


def test_ids_are_strictly_increasing_and_unique() -> None:
    values = [new_id() for _ in range(20_000)]
    assert values == sorted(values)
    assert len(set(values)) == len(values)


def test_is_uuid7_rejects_other_values() -> None:
    assert not is_uuid7(uuid.uuid4())
    assert not is_uuid7("not-a-uuid")
    assert not is_uuid7("")
