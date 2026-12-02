import json
import logging
import os
import boto3
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(logging.INFO)

BEDROCK_REGION = os.environ.get("BEDROCK_REGION", "us-east-1")
BEDROCK_MODEL_ID = os.environ.get("BEDROCK_MODEL_ID", "us.anthropic.claude-sonnet-4-6")
ALLOWED_ORIGIN = os.environ.get("ALLOWED_ORIGIN", "*")

bedrock_runtime = boto3.client("bedrock-runtime", region_name=BEDROCK_REGION)

PROMPT_TEMPLATE = """<Role>
Your role is to enhance the user prompt that is given to you by providing additional details to the prompt. The end goal is to
convert the user prompt into a short video clip, so it is necessary to provide as much visual and cinematic information as you can.
</Role>
<Task>
You must add details to the user prompt in order to enhance it for video generation. You must provide a 1 paragraph response. No more and no less.
Only include the enhanced prompt in your response. Do not include anything else.
</Task>
<Prompt>
{prompt}
</Prompt>"""


def _response(status_code: int, body: dict) -> dict:
    return {
        "statusCode": status_code,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": ALLOWED_ORIGIN,
            "Access-Control-Allow-Headers": "Content-Type,Authorization",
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

    original_prompt = (payload.get("prompt") or "").strip()
    if not original_prompt:
        return _response(400, {"error": "Field 'prompt' is required."})

    try:
        result = bedrock_runtime.converse(
            modelId=BEDROCK_MODEL_ID,
            messages=[
                {
                    "role": "user",
                    "content": [{"text": PROMPT_TEMPLATE.format(prompt=original_prompt)}],
                }
            ],
            inferenceConfig={
                "maxTokens": 1024,
                "temperature": 0.1,
            },
        )
        content_blocks = result.get("output", {}).get("message", {}).get("content", [])
        enhanced_prompt = "".join(
            block.get("text", "") for block in content_blocks if "text" in block
        ).strip()

        if not enhanced_prompt:
            return _response(502, {"error": "Model returned an empty response."})

        return _response(
            200,
            {
                "enhanced_prompt": enhanced_prompt,
                "model_id": BEDROCK_MODEL_ID,
            },
        )
    except ClientError as exc:
        logger.exception("Bedrock invocation failed")
        return _response(502, {"error": f"Bedrock error: {exc.response['Error']['Message']}"})
    except Exception as exc:
        logger.exception("Unexpected error enhancing prompt")
        return _response(500, {"error": str(exc)})
