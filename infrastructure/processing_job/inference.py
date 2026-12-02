import gc
import logging
import os

import boto3
import numpy as np
import torch
from diffusers import (
    AutoencoderKLWan,
    BitsAndBytesConfig,
    WanImageToVideoPipeline,
    WanPipeline,
    WanTransformer3DModel,
)
from diffusers.utils import export_to_video, load_image

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)
logger.addHandler(logging.StreamHandler())

os.environ["HF_HUB_ENABLE_HF_TRANSFER"] = "1"
region = os.environ["region"]
cloudwatch = boto3.client("cloudwatch", region_name=region)

NUM_INFERENCE_STEPS = 40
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

gpu_vram_gb = (
    torch.cuda.get_device_properties(0).total_memory / (1024**3)
    if torch.cuda.is_available()
    else 0.0
)
logger.info("image_filename: %s | GPU VRAM: %.1f GB", image_filename, gpu_vram_gb)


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
logger.info("Prompt length: %d chars", len(prompt))

is_i2v = bool(image_filename)
model_id = (
    "Wan-AI/Wan2.2-I2V-A14B-Diffusers"
    if is_i2v
    else "Wan-AI/Wan2.2-T2V-A14B-Diffusers"
)
pipe_cls = WanImageToVideoPipeline if is_i2v else WanPipeline
logger.info("Using model: %s", model_id)

# Phase 1: Load ONLY the UMT5 text encoder (~11.4 GB), encode prompt on GPU, then free it
# so it never sits in 32 GB CPU RAM alongside the dual 14B transformers.
emit_progress_metric(15)
logger.info("Phase 1: Encoding prompt with UMT5 text encoder")
enc_kwargs = {
    "transformer": None,
    "transformer_2": None,
    "vae": None,
    "torch_dtype": torch.bfloat16,
}
if is_i2v:
    enc_kwargs["image_encoder"] = None

enc_pipe = pipe_cls.from_pretrained(model_id, **enc_kwargs)
enc_pipe.text_encoder.to("cuda")
with torch.no_grad():
    prompt_embeds, negative_prompt_embeds = enc_pipe.encode_prompt(
        prompt=prompt,
        negative_prompt=NEGATIVE_PROMPT,
        do_classifier_free_guidance=True,
        device=torch.device("cuda"),
        dtype=torch.bfloat16,
    )
prompt_embeds = prompt_embeds.to("cpu")
negative_prompt_embeds = negative_prompt_embeds.to("cpu")
del enc_pipe
gc.collect()
torch.cuda.empty_cache()
logger.info("Phase 1 complete: freed UMT5 text encoder")

# Phase 2: Load both 14B MoE experts in 4-bit NF4 (~8.2 GB each on GPU, low CPU RAM peak)
emit_progress_metric(22)
bnb_config = BitsAndBytesConfig(
    load_in_4bit=True,
    bnb_4bit_quant_type="nf4",
    bnb_4bit_compute_dtype=torch.bfloat16,
)

logger.info("Phase 2: Loading high-noise transformer (4-bit NF4)")
transformer = WanTransformer3DModel.from_pretrained(
    model_id,
    subfolder="transformer",
    quantization_config=bnb_config,
    torch_dtype=torch.bfloat16,
)
gc.collect()

emit_progress_metric(30)
logger.info("Phase 2: Loading low-noise transformer_2 (4-bit NF4)")
transformer_2 = WanTransformer3DModel.from_pretrained(
    model_id,
    subfolder="transformer_2",
    quantization_config=bnb_config,
    torch_dtype=torch.bfloat16,
)
gc.collect()

emit_progress_metric(35)
logger.info("Phase 2: Loading AutoencoderKLWan (float32)")
vae = AutoencoderKLWan.from_pretrained(
    model_id,
    subfolder="vae",
    torch_dtype=torch.float32,
).to("cuda")
if hasattr(vae, "enable_tiling"):
    vae.enable_tiling()

pipe = pipe_cls.from_pretrained(
    model_id,
    tokenizer=None,
    text_encoder=None,
    transformer=transformer,
    transformer_2=transformer_2,
    vae=vae,
    torch_dtype=torch.bfloat16,
)
if is_i2v and getattr(pipe, "image_encoder", None) is not None:
    pipe.image_encoder.to("cuda")

if torch.cuda.is_available():
    logger.info(
        "GPU VRAM allocated after load: %.2f GB / %.1f GB",
        torch.cuda.memory_allocated() / (1024**3),
        gpu_vram_gb,
    )

# Pick resolution/frames that fit comfortably in available VRAM
high_vram = gpu_vram_gb >= 40.0
num_frames = 81 if high_vram else 49

emit_progress_metric(40)
call_kwargs = {
    "prompt": None,
    "negative_prompt": None,
    "prompt_embeds": prompt_embeds.to("cuda"),
    "negative_prompt_embeds": negative_prompt_embeds.to("cuda"),
    "num_frames": num_frames,
    "num_inference_steps": NUM_INFERENCE_STEPS,
    "callback_on_step_end": callback_fn,
}

if is_i2v:
    image_file_path = os.path.join(image_path, image_filename)
    logger.info("Looking for image at: %s", image_file_path)
    image = load_image(image_file_path)
    max_area = (720 * 1280) if high_vram else (480 * 832)
    aspect_ratio = image.height / image.width
    mod_value = pipe.vae_scale_factor_spatial * pipe.transformer.config.patch_size[1]
    height = round(np.sqrt(max_area * aspect_ratio)) // mod_value * mod_value
    width = round(np.sqrt(max_area / aspect_ratio)) // mod_value * mod_value
    image = image.resize((width, height))

    call_kwargs.update(
        {
            "image": image,
            "height": height,
            "width": width,
            "guidance_scale": 3.5,
        }
    )
    logger.info("Starting Wan2.2 I2V inference (%dx%d, %d frames)", width, height, num_frames)
else:
    height, width = (720, 1280) if high_vram else (480, 832)
    call_kwargs.update(
        {
            "height": height,
            "width": width,
            "guidance_scale": 4.0,
            "guidance_scale_2": 3.0,
        }
    )
    logger.info("Starting Wan2.2 T2V inference (%dx%d, %d frames)", width, height, num_frames)

video = pipe(**call_kwargs).frames[0]

logger.info("Exporting video to path: %s", output_path)
emit_progress_metric(96)
export_to_video(video, output_path, fps=FPS)
emit_progress_metric(100)
logger.info("Done!")
