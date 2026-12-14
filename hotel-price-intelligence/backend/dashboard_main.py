# Standalone FastAPI entry point for the dashboard service on loopback
from app.dashboard.app import create_app

app = create_app()

if __name__ == "__main__":
    import uvicorn

    from app.dashboard.settings import load_settings

    settings = load_settings()
    uvicorn.run(app, host=settings.host, port=settings.port, workers=1, log_level="info")
