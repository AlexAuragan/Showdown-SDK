from scripts.download_dex import DEX_DATA_DIRECTORY
from showdown_sdk.models import dex


def test_download_dex_targets_runtime_data_directory() -> None:
    assert DEX_DATA_DIRECTORY == dex.root
    assert DEX_DATA_DIRECTORY.is_dir()
