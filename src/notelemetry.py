"""Turns off Gradio's analytics and Hugging Face's telemetry for this process and
its children. Both libraries read these once, so import this BEFORE gradio,
huggingface_hub or imgutils."""
import os

os.environ["GRADIO_ANALYTICS_ENABLED"] = "False"  # gradio compares it with "True"
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
