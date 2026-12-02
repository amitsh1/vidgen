import json
import logging
import boto3
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(logging.INFO)

cognito_client = boto3.client("cognito-idp")

PROVIDER_NAME = "Google"
ATTRIBUTE_MAPPING = {
    "email": "email",
    "name": "name",
    "picture": "picture",
}


def _read_google_credentials(secret_arn: str) -> tuple[str, str]:
    arn_parts = secret_arn.split(":")
    secret_region = arn_parts[3] if len(arn_parts) > 3 and arn_parts[3] else None
    secrets_client = boto3.client("secretsmanager", region_name=secret_region)
    resp = secrets_client.get_secret_value(SecretId=secret_arn)
    raw = resp.get("SecretString")
    if not raw:
        raise ValueError(f"Secret '{secret_arn}' does not contain a SecretString.")

    payload = json.loads(raw)
    creds = payload.get("web") or payload.get("installed") or payload
    client_id = (creds.get("client_id") or "").strip()
    client_secret = (creds.get("client_secret") or "").strip()
    if not client_id or not client_secret:
        raise ValueError(
            "Secret JSON must contain non-empty 'client_id' and 'client_secret' "
            "(either at top level or under 'web')."
        )
    return client_id, client_secret


def _upsert_google_idp(user_pool_id: str, secret_arn: str) -> None:
    client_id, client_secret = _read_google_credentials(secret_arn)
    provider_details = {
        "client_id": client_id,
        "client_secret": client_secret,
        "authorize_scopes": "profile email openid",
    }

    try:
        cognito_client.describe_identity_provider(
            UserPoolId=user_pool_id,
            ProviderName=PROVIDER_NAME,
        )
        exists = True
    except ClientError as exc:
        if exc.response["Error"].get("Code") == "ResourceNotFoundException":
            exists = False
        else:
            raise

    if exists:
        logger.info("Updating Google IdP on User Pool %s", user_pool_id)
        cognito_client.update_identity_provider(
            UserPoolId=user_pool_id,
            ProviderName=PROVIDER_NAME,
            ProviderDetails=provider_details,
            AttributeMapping=ATTRIBUTE_MAPPING,
        )
    else:
        logger.info("Creating Google IdP on User Pool %s", user_pool_id)
        cognito_client.create_identity_provider(
            UserPoolId=user_pool_id,
            ProviderName=PROVIDER_NAME,
            ProviderType="Google",
            ProviderDetails=provider_details,
            AttributeMapping=ATTRIBUTE_MAPPING,
        )


def _delete_google_idp(user_pool_id: str) -> None:
    try:
        cognito_client.delete_identity_provider(
            UserPoolId=user_pool_id,
            ProviderName=PROVIDER_NAME,
        )
        logger.info("Deleted Google IdP on User Pool %s", user_pool_id)
    except ClientError as exc:
        if exc.response["Error"].get("Code") == "ResourceNotFoundException":
            logger.info("Google IdP already absent on User Pool %s", user_pool_id)
        else:
            raise


def handler(event, context):
    request_type = event["RequestType"]
    props = event["ResourceProperties"]
    user_pool_id = props["UserPoolId"]
    secret_arn = props["SecretArn"]
    physical_id = f"{user_pool_id}:{PROVIDER_NAME}"

    if request_type in ("Create", "Update"):
        _upsert_google_idp(user_pool_id, secret_arn)
    elif request_type == "Delete":
        _delete_google_idp(user_pool_id)

    return {"PhysicalResourceId": physical_id}
