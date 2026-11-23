"""okareo_tests.common is read from outside this repo: okareo_server's sdk_httpx_mock_compat pytest plugin, which
runs this suite after each server release, imports BASE_URL from it.
"""

from okareo_tests import common

from okareo.common import BASE_URL


def test_common_exports_the_base_url_the_server_plugin_reads() -> None:
    assert common.BASE_URL == BASE_URL
