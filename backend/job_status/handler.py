import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(logging.INFO)

AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")
INPUT_BUCKET = os.environ.get("INPUT_BUCKET_NAME", "")
OUTPUT_BUCKET = os.environ["OUTPUT_BUCKET_NAME"]
ALLOWED_ORIGIN = os.environ.get("ALLOWED_ORIGIN", "*")

s3_client = boto3.client(
    "s3",
    region_name=AWS_REGION,
    config=Config(signature_version="s3v4"),
)
sagemaker_client = boto3.client("sagemaker", region_name=AWS_REGION)
cloudwatch_client = boto3.client("cloudwatch", region_name=AWS_REGION)


def _response(status_code: int, body: dict) -> dict:
    return {
        "statusCode": status_code,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": ALLOWED_ORIGIN,
            "Access-Control-Allow-Headers": "Content-Type,Authorization",
            "Access-Control-Allow-Methods": "GET,OPTIONS",
        },
        "body": json.dumps(body),
    }


def _parse_s3_uri(uri: str):
    if not uri or not uri.startswith("s3://"):
        return None, None
    without_scheme = uri[5:]
    parts = without_scheme.split("/", 1)
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return None, None
    return parts[0], parts[1]


def _read_prompt(bucket: str, key: str):
    if not bucket or not key:
        return None
    try:
        obj = s3_client.get_object(Bucket=bucket, Key=key)
        return obj["Body"].read().decode("utf-8", errors="replace").strip()
    except ClientError:
        return None
    except Exception:
        logger.exception("Unexpected error reading prompt s3://%s/%s", bucket, key)
        return None


def _get_progress_percentage(job_name: str, status: str) -> int:
    if status == "Completed":
        return 100
    if status in ("Failed", "Stopped"):
        return 0

    try:
        now = datetime.now(timezone.utc)
        resp = cloudwatch_client.get_metric_data(
            MetricDataQueries=[
                {
                    "Id": "progress",
                    "MetricStat": {
                        "Metric": {
                            "Namespace": "/aws/sagemaker/ProcessingJobs",
                            "MetricName": "ProgressPercentage",
                            "Dimensions": [
                                {"Name": "ProcessingJobName", "Value": job_name}
                            ],
                        },
                        "Period": 60,
                        "Stat": "Maximum",
                    },
                    "ReturnData": True,
                }
            ],
            StartTime=now - timedelta(hours=3),
            EndTime=now,
        )
        values = resp.get("MetricDataResults", [{}])[0].get("Values", [])
        if not values:
            return 10
        raw_val = max(values)
        # inference.py emits 0.0..1.0; clamp cleanly to 0..99 while still InProgress
        pct = int(round(raw_val * 100)) if raw_val <= 1.0 else int(round(raw_val))
        return max(10, min(99, pct))
    except Exception:
        logger.exception("Failed fetching CloudWatch progress metric for %s", job_name)
        return 10


def _list_recent_jobs() -> dict:
    try:
        resp = sagemaker_client.list_processing_jobs(
            NameContains="video-gen-",
            SortBy="CreationTime",
            SortOrder="Descending",
            MaxResults=10,
        )
        summaries = resp.get("ProcessingJobSummaries", [])
        jobs = []
        for item in summaries:
            name = item["ProcessingJobName"]
            jobs.append(
                {
                    "job_name": name,
                    "video_uid": name.removeprefix("video-gen-"),
                    "status": item["ProcessingJobStatus"],
                    "creation_time": item["CreationTime"].isoformat()
                    if item.get("CreationTime")
                    else None,
                    "failure_reason": item.get("FailureReason", ""),
                    "prompt": None,
                }
            )

        if INPUT_BUCKET and jobs:
            def _fetch(job):
                job["prompt"] = _read_prompt(INPUT_BUCKET, f"input/{job['video_uid']}.txt")

            with ThreadPoolExecutor(max_workers=5) as pool:
                list(pool.map(_fetch, jobs))

        return _response(200, {"jobs": jobs})
    except ClientError as exc:
        logger.exception("Failed listing processing jobs")
        return _response(502, {"error": exc.response["Error"]["Message"]})


def _describe_job(job_name: str) -> dict:
    try:
        resp = sagemaker_client.describe_processing_job(ProcessingJobName=job_name)
    except ClientError as exc:
        code = exc.response["Error"].get("Code", "")
        if code in ("ValidationException", "ResourceNotFound"):
            return _response(404, {"error": f"Processing job '{job_name}' not found."})
        logger.exception("Failed describing processing job %s", job_name)
        return _response(502, {"error": exc.response["Error"]["Message"]})

    status = resp["ProcessingJobStatus"]
    video_uid = job_name.removeprefix("video-gen-")
    progress = _get_progress_percentage(job_name, status)
    instance_type = (
        resp.get("ProcessingResources", {})
        .get("ClusterConfig", {})
        .get("InstanceType")
    )

    inputs_by_name = {
        inp.get("InputName"): inp.get("S3Input", {}).get("S3Uri", "")
        for inp in resp.get("ProcessingInputs", [])
    }

    prompt_bucket, prompt_key = _parse_s3_uri(inputs_by_name.get("text_input", ""))
    if not prompt_bucket and INPUT_BUCKET:
        prompt_bucket, prompt_key = INPUT_BUCKET, f"input/{video_uid}.txt"
    prompt_text = _read_prompt(prompt_bucket, prompt_key)

    has_image = "image_input" in inputs_by_name or bool(
        resp.get("Environment", {}).get("image_filename")
    )
    mode = "image-to-video" if has_image else "text-to-video"
    input_image_url = None
    if "image_input" in inputs_by_name:
        img_bucket, img_key = _parse_s3_uri(inputs_by_name["image_input"])
        if img_bucket and img_key and img_bucket == INPUT_BUCKET:
            try:
                input_image_url = s3_client.generate_presigned_url(
                    "get_object",
                    Params={"Bucket": img_bucket, "Key": img_key},
                    ExpiresIn=3600,
                )
            except ClientError:
                logger.warning("Failed generating presigned URL for input image %s", img_key)

    creation_time = resp.get("CreationTime")
    start_time = resp.get("ProcessingStartTime")
    end_time = resp.get("ProcessingEndTime")
    duration_seconds = None
    ref_start = start_time or creation_time
    if ref_start:
        ref_end = end_time or datetime.now(timezone.utc)
        duration_seconds = max(0, int((ref_end - ref_start).total_seconds()))

    body = {
        "job_name": job_name,
        "video_uid": video_uid,
        "status": status,
        "progress": progress,
        "instance_type": instance_type,
        "mode": mode,
        "prompt": prompt_text,
        "input_image_url": input_image_url,
        "failure_reason": resp.get("FailureReason", ""),
        "creation_time": creation_time.isoformat() if creation_time else None,
        "start_time": start_time.isoformat() if start_time else None,
        "end_time": end_time.isoformat() if end_time else None,
        "duration_seconds": duration_seconds,
        "video_url": None,
        "download_url": None,
    }

    if status == "Completed":
        video_key = f"output/{video_uid}/generated_video.mp4"
        try:
            body["video_url"] = s3_client.generate_presigned_url(
                "get_object",
                Params={
                    "Bucket": OUTPUT_BUCKET,
                    "Key": video_key,
                    "ResponseContentType": "video/mp4",
                },
                ExpiresIn=3600,
            )
            body["download_url"] = s3_client.generate_presigned_url(
                "get_object",
                Params={
                    "Bucket": OUTPUT_BUCKET,
                    "Key": video_key,
                    "ResponseContentType": "video/mp4",
                    "ResponseContentDisposition": f'attachment; filename="{video_uid}_generated_video.mp4"',
                },
                ExpiresIn=3600,
            )
        except ClientError as exc:
            logger.exception("Failed generating presigned URL for %s", video_key)
            body["failure_reason"] = f"Video ready, but presigned URL failed: {exc.response['Error']['Message']}"

    return _response(200, body)


def handler(event, context):
    path_params = event.get("pathParameters") or {}
    job_name = (path_params.get("job_name") or "").strip()

    if not job_name:
        return _list_recent_jobs()

    return _describe_job(job_name)
