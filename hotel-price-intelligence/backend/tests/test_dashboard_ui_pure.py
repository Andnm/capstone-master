"""Test thuần của logic UI (U1/U2 của GPT 14) chạy bằng Node trên MÃ THẬT `dashboard-frontend/lib/*.ts` (transpile bằng TypeScript compiler, fetch/timer giả),
cộng guard cấu trúc được kiểm trên PHẢN HỒI THẬT do API sinh từ snapshot tổng hợp (pydantic → JSON). Không mạng, không backend ngoài app in-process."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

import dashboard_fixtures as F
from app.dashboard.app import create_app
from app.dashboard.settings import Settings
from app.dashboard.store import load_store

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "dashboard-frontend"
SCRIPT = FRONTEND / "scripts" / "ui-pure-tests.mjs"
pytestmark = pytest.mark.skipif(shutil.which("node") is None or not SCRIPT.exists() or not (FRONTEND / "node_modules" / "typescript").exists(), reason="thiếu node/typescript của dashboard-frontend")
P = "/api/dashboard/v1"


def run_node(*extra: str):
    return subprocess.run(["node", str(SCRIPT), *extra], cwd=FRONTEND, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)


def dump(directory: Path, endpoint: str, label: str, body) -> None:
    (directory / f"{endpoint}__{label}.json").write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")


def dump_preview(directory: Path, tmp_path: Path, serving: Path) -> None:
    """Phản hồi `/preview/*` thật trên bản giữ nguyên giá: không có bản xem thử, rồi một bản tổng hợp đủ ba tín hiệu và khách sạn ngoài huấn luyện."""
    plain = F.SyncClient(create_app(Settings(serving_root=serving, cors_origins=())))
    dump(directory, "preview-info", "unavailable", plain.get(P + "/preview/info").json())

    def price(pair, h):
        if pair["hotelId"] == "p-80" and h == 1:
            return None                                                                    # thiếu mốc cần -> insufficient
        factor = 0.95 if pair["hotelId"] == "p-82" and h == 3 else 1 + F.PREVIEW_PCT[h] / 100.0   # p-82 -> wait
        return pair["currentPrice"] * factor

    preview_root = tmp_path / "preview"
    F.write_preview(preview_root, load_store(serving), price=price, seen=lambda pair, h: not (pair["hotelId"] == "anchor-hotel" and h == 7))
    client = F.SyncClient(create_app(Settings(serving_root=serving, cors_origins=(), preview_root=preview_root)))
    info = client.get(P + "/preview/info").json()
    assert info["available"] is True
    dump(directory, "preview-info", "available", info)
    for label, hotel, day, code in (("normal", "anchor-hotel", "2026-10-12", "book"), ("lead1", "anchor-hotel", "2026-10-05", "book"),
                                    ("wait", "p-82", "2026-10-12", "wait"), ("insufficient", "p-80", "2026-10-12", "insufficient")):
        body = client.get(P + "/preview/forecast", params={"hotelId": hotel, "checkIn": day}).json()
        assert body["signal"]["code"] == code, (label, body["signal"])
        dump(directory, "preview-forecast", label, body)
    for label, hotel in (("ok", "anchor-hotel"), ("insufficient", "lonely"), ("no_review", "norev")):
        body = client.get(P + "/preview/hotelier", params={"hotelId": hotel, "checkIn": "2026-10-12"}).json()
        assert bool(body["group"]["perHorizon"]) == (label == "ok"), (label, body["group"])
        dump(directory, "preview-hotelier", label, body)
    second_root = tmp_path / "preview-second"                                                    # bản thứ hai trên CÙNG snapshot, cùng giá, khác số đánh giá
    F.write_preview(second_root, load_store(serving), price=price, seen=lambda pair, h: not (pair["hotelId"] == "anchor-hotel" and h == 7), preview_id=F.OTHER_PREVIEW_ID,
                    mutate=lambda m, p, e: e["decision"].update(waited=11))
    second = F.SyncClient(create_app(Settings(serving_root=serving, cors_origins=(), preview_root=second_root)))
    anchor = {"hotelId": "anchor-hotel", "checkIn": "2026-10-12"}
    for endpoint in ("info", "forecast", "hotelier"):
        response = second.get(f"{P}/preview/{endpoint}", params=None if endpoint == "info" else anchor)
        assert response.status_code == 200 and response.json()["previewId"] == F.OTHER_PREVIEW_ID
        dump(directory, f"preview-{endpoint}", "second_build", response.json())


def test_ui_pure_logic_and_api_guard_pass_on_real_serialized_responses(tmp_path):
    out_dir = tmp_path / "responses"
    out_dir.mkdir()
    for variant, classifier in (("plain", False), ("classifier", True)):
        root = tmp_path / f"serving-{variant}"
        F.write_snapshot(root, classifier_available=classifier)
        client = F.SyncClient(create_app(Settings(serving_root=root, cors_origins=())))
        get = lambda path, **params: client.get(P + path, params=params).json()   # noqa: E731
        dump(out_dir, "config", variant, get("/config"))
        dump(out_dir, "hotels", variant, get("/hotels"))
        dump(out_dir, "model-info", variant, get("/model-info"))
        for label, hotel, day in (("normal", "anchor-hotel", "2026-10-12"), ("lead1", "anchor-hotel", "2026-10-05"), ("cold_null_span", "noname-slug", "2026-10-12")):
            dump(out_dir, "forecast", f"{variant}_{label}", get("/forecast", hotelId=hotel, checkIn=day))
        for label, hotel in (("ok", "anchor-hotel"), ("insufficient", "lonely"), ("no_review", "norev"), ("cold", "noname-slug")):
            dump(out_dir, "hotelier", f"{variant}_{label}", get("/hotelier", hotelId=hotel, checkIn="2026-10-12"))
    root = tmp_path / "serving-baseline"
    F.write_snapshot(root, baseline=True)
    client = F.SyncClient(create_app(Settings(serving_root=root, cors_origins=())))
    dump(out_dir, "config", "baseline", client.get(P + "/config").json())
    dump(out_dir, "model-info", "baseline", client.get(P + "/model-info").json())
    for endpoint in ("forecast", "hotelier"):
        dump(out_dir, endpoint, "baseline", client.get(f"{P}/{endpoint}", params={"hotelId": "anchor-hotel", "checkIn": "2026-10-12"}).json())
    dump_preview(out_dir, tmp_path, root)
    result = run_node("--responses", str(out_dir))
    assert result.returncode == 0, (result.stdout + result.stderr)[-1500:]
    assert "ui-pure-tests: OK" in result.stdout and "gồm phản hồi API thật" in result.stdout


def test_ui_pure_logic_alone_passes():
    result = run_node()
    assert result.returncode == 0, (result.stdout + result.stderr)[-1500:]
    assert "ui-pure-tests: OK" in result.stdout
