"""Unit tests for the 5 MCP code-navigation tools in web/ai/mcp_code_tools.py & telua_vectordb_mcp.py."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from web.ai import mcp_code_tools as mct
from web.ai import telua_vectordb_mcp as mcp_srv


SAMPLE_JAVA = """\
package com.oem.audio;

public class CarVolumeHelper {
    public static final int SWC_SWITCH_TYPE_B = 2;
    private final AudioPolicy mPolicy;
    private int mSWCType = SWC_SWITCH_TYPE_B;

    public CarVolumeHelper(AudioPolicy policy) {
        this.mPolicy = policy;
    }

    public void onVolumeAdjustment(int groupId) {
        if (groupId < 0) {
            Log.e(TAG, "onVolumeAdjustment: no valid volume group for id=" + groupId);
            return;
        }
        if (mSWCType == SWC_SWITCH_TYPE_B) {
            mPolicy.applyStep(groupId);
        }
    }
}
"""


class TestMcpCodeTools(unittest.TestCase):
    def test_mcp_tools_list_includes_all_5_new_tools(self):
        resp = mcp_srv.handle_mcp_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
        names = {t["name"] for t in resp["result"]["tools"]}
        for expected in (
            "read_file_chunk",
            "find_references",
            "git_history",
            "list_symbols_in_file",
            "search_by_error",
            "query_code_graph",
        ):
            self.assertIn(expected, names)

    def test_all_5_tools_via_mcp_handle_request(self):
        with tempfile.TemporaryDirectory() as td:
            src_dir = Path(td) / "src"
            src_dir.mkdir()
            java_file = src_dir / "CarVolumeHelper.java"
            java_file.write_text(SAMPLE_JAVA, encoding="utf-8")

            outside_file = Path(td) / "secret_outside.txt"
            outside_file.write_text("top secret", encoding="utf-8")

            fake_sources = [{"id": "oem_audio", "dir": str(src_dir), "enabled": True}]

            with patch.object(mct, "_get_configured_sources", return_value=fake_sources), \
                 patch.object(mct, "_get_allowed_roots", return_value=[src_dir.resolve()]):
                # 1. read_file_chunk around line 14
                r1 = mcp_srv.handle_mcp_request({
                    "jsonrpc": "2.0", "id": 10, "method": "tools/call",
                    "params": {"name": "read_file_chunk", "arguments": {"path": str(java_file), "line": 14, "context_lines": 3}},
                })
                txt1 = r1["result"]["content"][0]["text"]
                self.assertFalse(r1["result"]["isError"])
                self.assertIn(">>> 14 |", txt1)
                self.assertIn("no valid volume group", txt1)

                # Security: outside root MUST be blocked
                r_sec = mcp_srv.handle_mcp_request({
                    "jsonrpc": "2.0", "id": 11, "method": "tools/call",
                    "params": {"name": "read_file_chunk", "arguments": {"path": str(outside_file)}},
                })
                self.assertTrue(r_sec["result"]["isError"])
                self.assertIn("Access denied", r_sec["result"]["content"][0]["text"])

                # 2. find_references for constant SWC_SWITCH_TYPE_B and field mSWCType
                r2 = mcp_srv.handle_mcp_request({
                    "jsonrpc": "2.0", "id": 12, "method": "tools/call",
                    "params": {"name": "find_references", "arguments": {"symbol": "SWC_SWITCH_TYPE_B"}},
                })
                txt2 = r2["result"]["content"][0]["text"]
                self.assertFalse(r2["result"]["isError"])
                self.assertIn("CarVolumeHelper.java:4", txt2)
                self.assertIn("CarVolumeHelper.java:17", txt2)

                # 3. git_history (log + blame with mocked subprocess)
                with patch("web.ai.mcp_code_tools.subprocess.run") as mock_git:
                    mock_git.side_effect = [
                        MagicMock(returncode=0, stdout="a1b2c3d | 2026-12-30 | dev | Fix SWC volume step", stderr=""),
                        MagicMock(returncode=0, stdout="a1b2c3d (dev 2026-12-30 14) Log.e(TAG, ...);", stderr=""),
                    ]
                    r3 = mcp_srv.handle_mcp_request({
                        "jsonrpc": "2.0", "id": 13, "method": "tools/call",
                        "params": {"name": "git_history", "arguments": {"path": str(java_file), "mode": "both", "start_line": 12, "end_line": 18}},
                    })
                    txt3 = r3["result"]["content"][0]["text"]
                    self.assertFalse(r3["result"]["isError"])
                    self.assertIn("Fix SWC volume step", txt3)
                    self.assertIn("Blame:", txt3)
                    self.assertFalse(mock_git.call_args_list[0].kwargs.get("shell"))

                # 4. list_symbols_in_file
                r4 = mcp_srv.handle_mcp_request({
                    "jsonrpc": "2.0", "id": 14, "method": "tools/call",
                    "params": {"name": "list_symbols_in_file", "arguments": {"path": str(java_file)}},
                })
                txt4 = r4["result"]["content"][0]["text"]
                self.assertFalse(r4["result"]["isError"])
                self.assertIn("CarVolumeHelper", txt4)
                self.assertIn("onVolumeAdjustment", txt4)
                self.assertIn("AudioPolicy", txt4)

                # 5. search_by_error with full logcat line
                r5 = mcp_srv.handle_mcp_request({
                    "jsonrpc": "2.0", "id": 15, "method": "tools/call",
                    "params": {
                        "name": "search_by_error",
                        "arguments": {
                            "error_message": "12-30 10:12:01.123  1000  1001 E CarAudio: onVolumeAdjustment: no valid volume group for id=99",
                            "context_lines": 3,
                        },
                    },
                })
                txt5 = r5["result"]["content"][0]["text"]
                self.assertFalse(r5["result"]["isError"])
                self.assertIn("CarVolumeHelper.java", txt5)
                self.assertIn(">>> 14 |", txt5)


if __name__ == "__main__":
    unittest.main()
