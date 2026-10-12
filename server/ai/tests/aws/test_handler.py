from aws.handler import handler


def test_empty_batch_has_no_failures() -> None:
    assert handler({"Records": []}, None) == {"batchItemFailures": []}
