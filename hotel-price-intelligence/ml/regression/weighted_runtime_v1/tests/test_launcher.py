"""Test launcher weighted_runtime_v1: uu tien THAT (tien trinh con, Windows), duong loi chan giao cho CLI, manifest, bien nhan, giao doi so. KHONG fit, KHONG doc dataset."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import run_with_priority as L  # noqa: E402

windows_only = pytest.mark.skipif(os.name != "nt", reason="launcher chi ho tro Windows")


def _own_manifest(tmp_path) -> Path:
    m = tmp_path / "LAUNCHER_MANIFEST.json"
    m.write_text(json.dumps(L.build_launcher_manifest(HERE)), encoding="utf-8")
    return m


class FakeK32:
    def __init__(self, set_ok=True, get_value=L.BELOW_NORMAL_PRIORITY_CLASS):
        self.set_ok, self.get_value, self.calls = set_ok, get_value, []

    def GetCurrentProcess(self):
        return -1

    def SetPriorityClass(self, handle, cls):
        self.calls.append(("set", handle, cls))
        return 1 if self.set_ok else 0

    def GetPriorityClass(self, handle):
        self.calls.append(("get", handle))
        return self.get_value


def test_failure_modes_block_delegation_before_any_work(tmp_path):
    manifest = _own_manifest(tmp_path)
    called = []
    for k32 in (FakeK32(set_ok=False), FakeK32(get_value=0x20)):                        # SetPriorityClass tra 0 / doc lai thay uu tien BINH THUONG (0x20)
        rc = L.main(["--launcher-manifest", str(manifest), "--", "--run-id", "x"], delegate=lambda a: called.append(a) or 0, kernel32=k32)
        assert rc == 4
    assert called == []                                                                    # khong bao gio giao cho CLI khi uu tien khong dat


def test_success_delegates_exact_args_returns_cli_exit_code_and_writes_receipt(tmp_path):
    manifest = _own_manifest(tmp_path)
    receipt = tmp_path / "receipt.json"
    got = []
    rc = L.main(["--launcher-manifest", str(manifest), "--priority-receipt", str(receipt), "--", "--run-id", "wl_x", "--run-role", "primary_dev"],
                delegate=lambda a: got.append(list(a)) or 3, kernel32=FakeK32())
    assert rc == 3 and got == [["--run-id", "wl_x", "--run-role", "primary_dev"]]       # ma thoat cua CLI duoc giu nguyen
    data = json.loads(receipt.read_text(encoding="utf-8"))
    assert data["verified"] is True and data["priority_class"] == "0x4000" and data["delegated_argv"] == got[0] and data["launcher"]["n_files"] >= 3
    with pytest.raises(FileExistsError):                                                  # bien nhan la tep MOI, khong ghi de
        L.main(["--launcher-manifest", str(manifest), "--priority-receipt", str(receipt), "--", "--run-id", "y"], delegate=lambda a: 0, kernel32=FakeK32())


def test_args_and_manifest_validation(tmp_path, capsys):
    manifest = _own_manifest(tmp_path)
    assert L.main(["--launcher-manifest", str(manifest)], delegate=lambda a: 0, kernel32=FakeK32()) == 2          # thieu `--` + doi so CLI
    assert L.main(["--", "--run-id", "x"], delegate=lambda a: 0, kernel32=FakeK32()) == 2                          # thieu manifest
    assert L.main(["--launcher-manifest", str(tmp_path / "missing.json"), "--", "--run-id", "x"], delegate=lambda a: 0, kernel32=FakeK32()) == 5
    bad = json.loads(manifest.read_text(encoding="utf-8"))
    bad["files"]["run_with_priority.py"]["sha256"] = "0" * 64
    tampered = tmp_path / "tampered.json"
    tampered.write_text(json.dumps(bad), encoding="utf-8")
    called = []
    assert L.main(["--launcher-manifest", str(tampered), "--", "--run-id", "x"], delegate=lambda a: called.append(a) or 0, kernel32=FakeK32()) == 5
    assert called == []                                                                   # manifest sai: khong dat uu tien, khong giao


def test_make_manifest_writes_new_file_only(tmp_path):
    out = tmp_path / "m.json"
    assert L.main(["--make-manifest", str(out)]) == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert "run_with_priority.py" in data["files"] and "tests/test_launcher.py" in data["files"] and len(data["launcher_sha256"]) == 64
    with pytest.raises(FileExistsError):
        L.main(["--make-manifest", str(out)])


@windows_only
def test_real_priority_is_below_normal_verified_independently_from_parent(tmp_path):
    """Tien trinh con that: launcher dat uu tien; CHA tu doc lai bang OpenProcess/GetPriorityClass voi chu ky 64-bit RIENG (khong dung ma launcher)."""
    import ctypes
    from ctypes import wintypes

    child_code = ("import sys, json; sys.path.insert(0, r'%s'); import run_with_priority as L; r = L.set_and_verify_below_normal(); print(json.dumps(r), flush=True); sys.stdin.readline()" % HERE)
    child = subprocess.Popen([sys.executable, "-B", "-c", child_code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        info = json.loads(child.stdout.readline())
        assert info["verified"] is True and info["priority_class"] == "0x4000" and info["pid"] == child.pid
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.OpenProcess.restype = wintypes.HANDLE
        k.GetPriorityClass.argtypes = [wintypes.HANDLE]
        k.GetPriorityClass.restype = wintypes.DWORD
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = k.OpenProcess(0x1000, False, child.pid)                                # PROCESS_QUERY_LIMITED_INFORMATION
        assert handle, f"OpenProcess that bai: {ctypes.get_last_error()}"
        try:
            assert k.GetPriorityClass(handle) == 0x4000
        finally:
            k.CloseHandle(handle)
    finally:
        child.stdin.write("done\n")
        child.stdin.flush()
        child.wait(timeout=30)


@windows_only
def test_original_defaultsignature_approach_fails_in_a_child_process_regression_oracle():
    """Tai hien loi goc (setter cu cua weighted_v1): chu ky ctypes mac dinh + handle gia -1 => SetPriorityClass tra 0. Chi chay trong tien trinh con."""
    code = ("import ctypes; k = ctypes.windll.kernel32; h = k.GetCurrentProcess(); r = k.SetPriorityClass(h, 0x4000); print(r, h)")
    out = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, timeout=30).stdout.split()
    assert out[0] == "0"                                                                 # cach cu that bai (day la ly do can launcher)


@windows_only
def test_real_launcher_cli_end_to_end_with_injected_delegate_in_child_process(tmp_path):
    """Chay launcher THAT (main) trong tien trinh con voi delegate tiem vao: uu tien duoc dat truoc, bien nhan ghi, ma thoat cua delegate duoc giu."""
    manifest = _own_manifest(tmp_path)
    receipt = tmp_path / "receipt.json"
    code = ("import sys, ctypes; sys.path.insert(0, r'%s'); import run_with_priority as L\n"
            "def d(a):\n    k = L._kernel32(); print('DELEGATE_SEES', hex(k.GetPriorityClass(k.GetCurrentProcess())), a, flush=True); return 7\n"
            "sys.exit(L.main(['--launcher-manifest', r'%s', '--priority-receipt', r'%s', '--', '--run-id', 'z'], delegate=d))" % (HERE, manifest, receipt))
    res = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, timeout=60)
    assert res.returncode == 7, res.stderr
    assert "DELEGATE_SEES 0x4000" in res.stdout and "'--run-id', 'z'" in res.stdout          # delegate chay TRONG tien trinh da ha uu tien
    assert json.loads(receipt.read_text(encoding="utf-8"))["priority_class"] == "0x4000"


def test_weighted_v1_code_is_untouched_when_manifest_r3_is_available():
    """Launcher khong sua 28 tep weighted_v1 da PASS CODE: neu CODE_MANIFEST_r3 co mat trong thread thi ma weighted_v1 phai van khop."""
    root = HERE.parents[3]                                                                 # .../CAPSTONE
    manifest = root / "discuss" / "weighted-loss-regression-20261110" / "artifacts" / "code" / "CODE_MANIFEST_r3.json"
    if not manifest.is_file():
        pytest.skip("CODE_MANIFEST_r3 khong co o workspace nay")
    recorded = json.loads(manifest.read_text(encoding="utf-8"))["files"]
    wv1 = HERE.parent / "weighted_v1"
    import hashlib

    for rel, meta in recorded.items():
        assert hashlib.sha256((wv1 / rel).read_bytes()).hexdigest() == meta["sha256"], f"weighted_v1/{rel} da bi doi"
    assert (HERE.parent / "weighted_runtime_v1").is_dir() and not (wv1 / "run_with_priority.py").exists()
