import json
import logging
import os
from datetime import datetime, timedelta, timezone
import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(logging.INFO)

AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")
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
            "Access-Control-Allow-Headers": "Content-Type",
            "Access-Control-Allow-Methods": "GET,OPTIONS",
        },
        "body": json.dumps(body),
    }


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
        jobs = []
        for item in resp.get("ProcessingJobSummaries", []):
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
                }
            )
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

    body = {
        "job_name": job_name,
        "video_uid": video_uid,
        "status": status,
        "progress": progress,
        "instance_type": instance_type,
        "failure_reason": resp.get("FailureReason", ""),
        "creation_time": resp["CreationTime"].isoformat()
        if resp.get("CreationTime")
        else None,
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
