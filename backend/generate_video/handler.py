import base64
import binascii
import json
import logging
import os
import uuid
import boto3
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(logging.INFO)

AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")
INPUT_BUCKET = os.environ["INPUT_BUCKET_NAME"]
OUTPUT_BUCKET = os.environ["OUTPUT_BUCKET_NAME"]
SAGEMAKER_ROLE_ARN = os.environ["SAGEMAKER_ROLE_ARN"]
VPC_SUBNETS = [s.strip() for s in os.environ["PROCESSING_JOB_VPC_SUBNETS"].split(",") if s.strip()]
SECURITY_GROUP_ID = os.environ["PROCESSING_JOB_SECURITY_GROUP_ID"]
ALLOWED_ORIGIN = os.environ.get("ALLOWED_ORIGIN", "*")

PYTORCH_IMAGE_URI = (
    f"763104351884.dkr.ecr.{AWS_REGION}.amazonaws.com/"
    "pytorch-inference:2.5.1-gpu-py311-cu124-ubuntu22.04-sagemaker"
)
ALLOWED_IMAGE_EXTS = {"png", "jpg", "jpeg"}
DEFAULT_INSTANCE_TYPE = "ml.g6e.xlarge"
ALLOWED_INSTANCE_TYPES = {
    "ml.g6e.xlarge",
    "ml.g5.4xlarge",
    "ml.g5.2xlarge",
    "ml.g6e.2xlarge",
    "ml.g6.4xlarge",
}

s3_client = boto3.client("s3", region_name=AWS_REGION)
sagemaker_client = boto3.client("sagemaker", region_name=AWS_REGION)


def _response(status_code: int, body: dict) -> dict:
    return {
        "statusCode": status_code,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": ALLOWED_ORIGIN,
            "Access-Control-Allow-Headers": "Content-Type",
            "Access-Control-Allow-Methods": "POST,OPTIONS",
        },
        "body": json.dumps(body),
    }


def handler(event, context):
    try:
        raw_body = event.get("body") or "{}"
        payload = json.loads(raw_body) if isinstance(raw_body, str) else raw_body
    except json.JSONDecodeError:
        return _response(400, {"error": "Invalid JSON request body."})

    prompt = (payload.get("prompt") or "").strip()
    if not prompt:
        return _response(400, {"error": "Field 'prompt' is required."})

    instance_type = (payload.get("instance_type") or DEFAULT_INSTANCE_TYPE).strip()
    if instance_type not in ALLOWED_INSTANCE_TYPES:
        return _response(
            400,
            {
                "error": f"Unsupported instance_type '{instance_type}'. Allowed: {', '.join(sorted(ALLOWED_INSTANCE_TYPES))}."
            },
        )

    image_b64 = payload.get("image_base64")
    image_name = payload.get("image_filename") or "image.jpg"

    video_uid = str(uuid.uuid4())
    job_name = f"video-gen-{video_uid}"
    prompt_key = f"input/{video_uid}.txt"

    try:
        s3_client.put_object(
            Bucket=INPUT_BUCKET,
            Key=prompt_key,
            Body=prompt.encode("utf-8"),
            ContentType="text/plain; charset=utf-8",
        )

        processing_inputs = [
            {
                "InputName": "text_input",
                "S3Input": {
                    "S3Uri": f"s3://{INPUT_BUCKET}/{prompt_key}",
                    "LocalPath": "/opt/ml/processing/input/text/",
                    "S3DataType": "S3Prefix",
                    "S3InputMode": "File",
                },
            },
            {
                "InputName": "scripts",
                "S3Input": {
                    "S3Uri": f"s3://{INPUT_BUCKET}/scripts",
                    "LocalPath": "/opt/ml/processing/scripts",
                    "S3DataType": "S3Prefix",
                    "S3InputMode": "File",
                },
            },
        ]

        job_env = {
            "prompt_filename": f"{video_uid}.txt",
            "text_path": "/opt/ml/processing/input/text",
            "region": AWS_REGION,
            "job_name": job_name,
        }

        mode = "text-to-video"
        if image_b64:
            if "," in image_b64:
                image_b64 = image_b64.split(",", 1)[1]
            try:
                image_bytes = base64.b64decode(image_b64, validate=True)
            except (binascii.Error, ValueError):
                return _response(400, {"error": "Invalid base64 image payload."})

            ext = os.path.splitext(image_name)[1].lstrip(".").lower() or "jpg"
            if ext not in ALLOWED_IMAGE_EXTS:
                return _response(
                    400,
                    {"error": f"Unsupported image format '.{ext}'. Allowed: png, jpg, jpeg."},
                )

            image_key = f"input/{video_uid}.{ext}"
            content_type = "image/png" if ext == "png" else "image/jpeg"
            s3_client.put_object(
                Bucket=INPUT_BUCKET,
                Key=image_key,
                Body=image_bytes,
                ContentType=content_type,
            )

            processing_inputs.insert(
                1,
                {
                    "InputName": "image_input",
                    "S3Input": {
                        "S3Uri": f"s3://{INPUT_BUCKET}/{image_key}",
                        "LocalPath": "/opt/ml/processing/input/image/",
                        "S3DataType": "S3Prefix",
                        "S3InputMode": "File",
                    },
                },
            )
            job_env["image_filename"] = f"{video_uid}.{ext}"
            job_env["image_path"] = "/opt/ml/processing/input/image"
            mode = "image-to-video"

        sagemaker_client.create_processing_job(
            ProcessingJobName=job_name,
            ProcessingResources={
                "ClusterConfig": {
                    "InstanceCount": 1,
                    "InstanceType": instance_type,
                    "VolumeSizeInGB": 200,
                }
            },
            AppSpecification={
                "ImageUri": PYTORCH_IMAGE_URI,
                "ContainerEntrypoint": [
                    "bash",
                    "-c",
                    "pip install -r /opt/ml/processing/scripts/requirements.txt && python /opt/ml/processing/scripts/inference.py",
                ],
            },
            ProcessingInputs=processing_inputs,
            ProcessingOutputConfig={
                "Outputs": [
                    {
                        "OutputName": "mp4_output",
                        "S3Output": {
                            "S3Uri": f"s3://{OUTPUT_BUCKET}/output/{video_uid}/",
                            "LocalPath": "/opt/ml/processing/output/",
                            "S3UploadMode": "EndOfJob",
                        },
                    }
                ]
            },
            Environment=job_env,
            RoleArn=SAGEMAKER_ROLE_ARN,
            StoppingCondition={"MaxRuntimeInSeconds": 7200},
            NetworkConfig={
                "EnableInterContainerTrafficEncryption": True,
                "EnableNetworkIsolation": False,
                "VpcConfig": {
                    "SecurityGroupIds": [SECURITY_GROUP_ID],
                    "Subnets": VPC_SUBNETS,
                },
            },
        )

        return _response(
            202,
            {
                "job_name": job_name,
                "video_uid": video_uid,
                "status": "InProgress",
                "mode": mode,
                "instance_type": instance_type,
            },
        )
    except ClientError as exc:
        logger.exception("AWS error starting processing job")
        return _response(502, {"error": exc.response["Error"]["Message"]})
    except Exception as exc:
        logger.exception("Unexpected error starting processing job")
        return _response(500, {"error": str(exc)})
