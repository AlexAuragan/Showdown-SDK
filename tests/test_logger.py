import logging
from pathlib import Path

from showdown_sdk.logger import LogManager, create_battle_file_handler


def test_battle_file_logging_needs_no_background_worker(tmp_path: Path) -> None:
    logs = LogManager(tag="sync-file-test")
    handler = create_battle_file_handler(tmp_path, filename="client_raw.txt")
    logs.add_handler(handler, loggers="protocol")
    room_id = "battle-gen4ou-42"

    try:
        record = logging.LogRecord(
            name=logs.protocol.name,
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg=">battle-message",
            args=(),
            exc_info=None,
        )
        record.__dict__["room_id"] = room_id
        logs.protocol.handle(record)

        path = logs.latest_raw_log_path()
        assert path is not None
        logs.close_room(room_id)
        assert ">battle-message" in path.read_text(encoding="utf-8")
    finally:
        logs.remove_handler(handler, loggers="protocol")
