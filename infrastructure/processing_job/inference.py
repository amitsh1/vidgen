import logging
import os

import boto3
import numpy as np
import torch
from diffusers import AutoencoderKLWan, WanImageToVideoPipeline, WanPipeline
from diffusers.schedulers.scheduling_unipc_multistep import UniPCMultistepScheduler
from diffusers.utils import export_to_video, load_image
from transformers import CLIPVisionModel

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)
logger.addHandler(logging.StreamHandler())

os.environ["HF_HUB_ENABLE_HF_TRANSFER"] = "1"
region = os.environ["region"]
cloudwatch = boto3.client("cloudwatch", region_name=region)

NUM_INFERENCE_STEPS = 50
NUM_FRAMES = 81
FPS = 16
NEGATIVE_PROMPT = (
    "Bright tones, overexposed, static, blurred details, subtitles, style, works, "
    "paintings, images, static, overall gray, worst quality, low quality, JPEG compression "
    "residue, ugly, incomplete, extra fingers, poorly drawn hands, poorly drawn faces, "
    "deformed, disfigured, misshapen limbs, fused fingers, still picture, messy background, "
    "three legs, many people in the background, walking backwards"
)

text_path = os.environ.get("text_path", "/opt/ml/processing/input/text")
image_path = os.environ.get("image_path", "/opt/ml/processing/input/image")
output_path = "/opt/ml/processing/output/generated_video.mp4"

prompt_filename = os.environ["prompt_filename"]
prompt_file_path = os.path.join(text_path, prompt_filename)
image_filename = os.environ.get("image_filename")
logger.info("image filename: %s", image_filename)


def emit_progress_metric(percentage: float) -> None:
    try:
        cloudwatch.put_metric_data(
            Namespace="/aws/sagemaker/ProcessingJobs",
            MetricData=[
                {
                    "MetricName": "ProgressPercentage",
                    "Value": percentage / 100.0,
                    "Unit": "Percent",
                    "Dimensions": [
                        {
                            "Name": "ProcessingJobName",
                            "Value": os.environ["job_name"],
                        }
                    ],
                }
            ],
        )
    except Exception as exc:
        logger.warning("Failed to emit progress metric: %s", exc)


def callback_fn(pipe, step, timestep, callback_kwargs):
    progress = 40.0 + ((step + 1) / NUM_INFERENCE_STEPS) * 55.0
    emit_progress_metric(progress)
    return callback_kwargs


logger.info("Reading prompt txt file in: %s", prompt_file_path)
with open(prompt_file_path, "r", encoding="utf-8") as file:
    prompt = file.read().strip()
logger.info("Prompt: %s", prompt)

if image_filename:
    logger.info("Running Wan2.1 Image-to-Video")
    model_id = "Wan-AI/Wan2.1-I2V-14B-480P-Diffusers"
    image_file_path = os.path.join(image_path, image_filename)
    logger.info("Looking for image at: %s", image_file_path)

    emit_progress_metric(20)
    image_encoder = CLIPVisionModel.from_pretrained(
        model_id,
        subfolder="image_encoder",
        torch_dtype=torch.float32,
    )
    vae = AutoencoderKLWan.from_pretrained(
        model_id,
        subfolder="vae",
        torch_dtype=torch.float32,
    )

    emit_progress_metric(30)
    pipe = WanImageToVideoPipeline.from_pretrained(
        model_id,
        vae=vae,
        image_encoder=image_encoder,
        torch_dtype=torch.bfloat16,
    )
    pipe.enable_sequential_cpu_offload()

    emit_progress_metric(40)
    image = load_image(image_file_path)
    max_area = 480 * 832
    aspect_ratio = image.height / image.width
    mod_value = pipe.vae_scale_factor_spatial * pipe.transformer.config.patch_size[1]
    height = round(np.sqrt(max_area * aspect_ratio)) // mod_value * mod_value
    width = round(np.sqrt(max_area / aspect_ratio)) // mod_value * mod_value
    image = image.resize((width, height))

    logger.info("Starting Wan2.1 I2V inference (%dx%d)", width, height)
    video = pipe(
        image=image,
        prompt=prompt,
        negative_prompt=NEGATIVE_PROMPT,
        height=height,
        width=width,
        num_frames=NUM_FRAMES,
        guidance_scale=5.0,
        num_inference_steps=NUM_INFERENCE_STEPS,
        callback_on_step_end=callback_fn,
    ).frames[0]
else:
    logger.info("Running Wan2.1 Text-to-Video (1.3B)")
    model_id = "Wan-AI/Wan2.1-T2V-1.3B-Diffusers"

    emit_progress_metric(20)
    vae = AutoencoderKLWan.from_pretrained(
        model_id,
        subfolder="vae",
        torch_dtype=torch.float32,
    )

    emit_progress_metric(30)
    pipe = WanPipeline.from_pretrained(
        model_id,
        vae=vae,
        torch_dtype=torch.bfloat16,
    )
    pipe.scheduler = UniPCMultistepScheduler.from_config(
        pipe.scheduler.config,
        flow_shift=5.0,
    )
    pipe.enable_model_cpu_offload()

    emit_progress_metric(40)
    logger.info("Starting Wan2.1 T2V inference (832x480)")
    video = pipe(
        prompt=prompt,
        negative_prompt=NEGATIVE_PROMPT,
        height=480,
        width=832,
        num_frames=NUM_FRAMES,
        guidance_scale=5.0,
        num_inference_steps=NUM_INFERENCE_STEPS,
        callback_on_step_end=callback_fn,
    ).frames[0]

logger.info("Exporting video to path: %s", output_path)
emit_progress_metric(96)
export_to_video(video, output_path, fps=FPS)
emit_progress_metric(100)
logger.info("Done!")
