"""Entrypoint for Hugging Face Gradio Spaces (runs Gradio without SSR and attaches FastAPI routes)."""

import threading
import gradio as gr
from main import app as fastapi_app

try:
    import spaces

    @spaces.GPU
    def _keep_zerogpu_happy() -> str:
        return "ok"
except Exception:
    pass

with gr.Blocks(title="MusicPlayer API") as demo:
    gr.Markdown("# MusicPlayer yt-dlp API\nRunning FastAPI + yt-dlp backend.")


def attach_routes() -> None:
    target_app = getattr(demo, "app", None) or getattr(
        getattr(demo, "server", None), "app", None
    )
    if target_app is not None and hasattr(target_app, "router"):
        for route in fastapi_app.routes:
            path = getattr(route, "path", "")
            if path in ("/health", "/search", "/trending", "/stream", "/proxy"):
                target_app.router.routes.insert(0, route)
        print("Attached FastAPI routes successfully!", flush=True)


threading.Timer(1.5, attach_routes).start()
demo.launch(ssr_mode=False)
