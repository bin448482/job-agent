"""防回归守卫：tests/ 下含测试文件的子目录必须可被根 unittest discover 递归发现。"""

import unittest
from pathlib import Path

TESTS_ROOT = Path(__file__).resolve().parent


class TestDiscoveryGuardTests(unittest.TestCase):
    """防止新增无 __init__.py 的测试子目录导致根 discover 静默漏收。"""

    def test_test_subdirectories_require_package_marker(self):
        """扫描 tests/ 下所有含 test_*.py 的子目录，缺少 __init__.py 时失败。"""
        missing = sorted(
            directory.relative_to(TESTS_ROOT).as_posix()
            for directory in TESTS_ROOT.rglob("*")
            if directory.is_dir()
            and any(directory.glob("test_*.py"))
            and not (directory / "__init__.py").is_file()
        )
        self.assertEqual(
            missing,
            [],
            "以下含 test_*.py 的子目录缺少 __init__.py，根 unittest discover 不会递归发现："
            f"{missing}",
        )

    def test_root_discovery_reaches_database_and_workflows_directories(self):
        """根 discover 入口应能递归发现 test_database 与 test_workflows 中的测试模块。"""
        suite = unittest.TestLoader().discover(str(TESTS_ROOT), pattern="test_*.py")
        discovered_modules = {
            ".".join(test_id.split(".")[:2])
            for test_id in self._iter_test_ids(suite)
        }
        for package in ("test_database", "test_workflows"):
            expected_modules = {
                f"{package}.{path.stem}"
                for path in (TESTS_ROOT / package).glob("test_*.py")
            }
            with self.subTest(package=package):
                self.assertTrue(expected_modules)
                self.assertLessEqual(
                    expected_modules,
                    discovered_modules,
                    "根 discover 未发现以下测试模块："
                    f"{sorted(expected_modules - discovered_modules)}",
                )

    @staticmethod
    def _iter_test_ids(suite):
        """递归展开测试套件，返回每个用例的完整测试 id。"""
        for test in suite:
            if isinstance(test, unittest.TestSuite):
                yield from TestDiscoveryGuardTests._iter_test_ids(test)
            else:
                yield test.id()


if __name__ == "__main__":
    unittest.main()
