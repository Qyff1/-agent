"""面向用户的文本安全回归测试。"""

import unittest

from agents.output_safety import sanitize_user_visible_text


class OutputSafetyTests(unittest.TestCase):
    """确保内部调用信息不会出现在聊天回复中。"""

    def test_removes_marked_tool_call_and_parameters(self):
        """调用标记、工具名、参数和服务器路径均不得展示。"""
        raw = """我立即启动审查流程，首先调用 read_local_file 查看文件内容。
[Tool Call]
{
  "name": "read_local_file",
  "arguments": {
    "file_path": "D:\\Enterprise-Field-Inspection-Agent\\storage\\uploads\\report.docx"
  }
}
"""
        safe = sanitize_user_visible_text(raw)
        self.assertIn("读取报告内容", safe)
        self.assertNotIn("read_local_file", safe)
        self.assertNotIn("Tool Call", safe)
        self.assertNotIn("arguments", safe)
        self.assertNotIn("Enterprise-Field-Inspection-Agent", safe)

    def test_redacts_standalone_server_path(self):
        """普通回复中的服务器绝对路径也应替换为业务称呼。"""
        safe = sanitize_user_visible_text(
            r"正在处理 D:\Enterprise-Field-Inspection-Agent\storage\uploads\report.docx"
        )
        self.assertEqual(safe, "正在处理 已上传文件")

    def test_keeps_normal_code_example(self):
        """与内部调用无关的普通代码块不应被误删。"""
        raw = "示例：\n```json\n{\"status\": \"ok\"}\n```"
        self.assertEqual(sanitize_user_visible_text(raw), raw)


if __name__ == "__main__":
    unittest.main()
