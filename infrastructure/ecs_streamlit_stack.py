import ast
import os
from aws_cdk import (
    aws_apigateway as apigateway,
    aws_cloudfront as cloudfront,
    aws_cloudfront_origins as origins,
    aws_cognito as cognito,
    aws_iam as iam,
    aws_kms as kms,
    aws_lambda as lambda_,
    aws_logs as logs,
    aws_s3 as s3,
    aws_s3_deployment as s3_deployment,
    custom_resources as cr,
    CfnOutput,
    CustomResource,
    Duration,
    RemovalPolicy,
    Stack,
)
from constructs import Construct
from cdk_nag import (
    NagSuppressions,
    NagPackSuppression,
)


class StreamlitEcsStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        NagSuppressions.add_stack_suppressions(
            self,
            [
                NagPackSuppression(
                    id="AwsSolutions-IAM4",
                    reason="AWS Lambda and API Gateway CloudWatch Logs roles require AWS managed execution policies",
                ),
                NagPackSuppression(
                    id="AwsSolutions-L1",
                    reason="CDK custom resource Lambda functions manage their own runtimes",
                ),
                NagPackSuppression(
                    id="AwsSolutions-IAM5",
                    reason="S3, KMS, SageMaker, and Bedrock cross-region actions require wildcard permissions",
                ),
                NagPackSuppression(
                    id="AwsSolutions-APIG3",
                    reason="API endpoints are authenticated with a Cognito User Pools Authorizer backed by Google OAuth",
                ),
                NagPackSuppression(
                    id="AwsSolutions-COG2",
                    reason="Authentication is federated through Google Identity Provider, which manages MFA",
                ),
                NagPackSuppression(
                    id="AwsSolutions-COG3",
                    reason="Cognito Advanced Security Mode is not required for this personal/sample app",
                ),
                NagPackSuppression(
                    id="AwsSolutions-CFR1",
                    reason="Geo restriction is not required for the static frontend; API access requires Cognito auth",
                ),
                NagPackSuppression(
                    id="AwsSolutions-CFR2",
                    reason="WAF is not required for static S3 frontend assets; API access requires Cognito auth",
                ),
                NagPackSuppression(
                    id="AwsSolutions-CFR3",
                    reason="S3 server access logging is enabled on the frontend origin bucket",
                ),
                NagPackSuppression(
                    id="AwsSolutions-CFR4",
                    reason="Using default CloudFront domain certificate without a custom ACM domain",
                ),
            ],
        )

        project_root = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..")
        )
        backend_dir = os.path.join(project_root, "backend")
        frontend_dir = os.path.join(project_root, "frontend")

        shared_key = kms.Key(
            self,
            "SharedKey",
            enable_key_rotation=True,
            removal_policy=RemovalPolicy.DESTROY,
            alias="alias/shared-encryption-key",
            description="Shared KMS key for all encrypted resources",
        )

        shared_key.add_to_resource_policy(
            iam.PolicyStatement(
                sid="Allow S3 to use the key",
                actions=["kms:Decrypt", "kms:GenerateDataKey"],
                principals=[iam.ServicePrincipal("s3.amazonaws.com")],
                resources=["*"],
            )
        )

        shared_key.add_to_resource_policy(
            iam.PolicyStatement(
                sid="Allow CloudWatch Logs to use the key",
                actions=[
                    "kms:Encrypt*",
                    "kms:Decrypt*",
                    "kms:ReEncrypt*",
                    "kms:GenerateDataKey*",
                    "kms:Describe*",
                ],
                principals=[iam.ServicePrincipal("logs.amazonaws.com")],
                resources=["*"],
            )
        )

        logs_bucket = s3.Bucket(
            self,
            "ALBLogsBucket",
            bucket_name=f"{self.account}-{self.region}-{construct_id}-logs".lower(),
            encryption=s3.BucketEncryption.S3_MANAGED,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            removal_policy=RemovalPolicy.DESTROY,
            auto_delete_objects=True,
        )

        input_bucket = s3.Bucket(
            self,
            "VideoInputBucket",
            bucket_name=f"{self.account}-{self.region}-{construct_id}-video-input".lower(),
            encryption=s3.BucketEncryption.KMS,
            bucket_key_enabled=True,
            enforce_ssl=True,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            versioned=True,
            encryption_key=shared_key,
            server_access_logs_bucket=logs_bucket,
            server_access_logs_prefix="input-bucket-logs/",
            removal_policy=RemovalPolicy.DESTROY,
            auto_delete_objects=True,
            lifecycle_rules=[
                s3.LifecycleRule(
                    expiration=Duration.days(90),
                    noncurrent_version_expiration=Duration.days(7),
                )
            ],
        )

        output_bucket = s3.Bucket(
            self,
            "VideoOutputBucket",
            bucket_name=f"{self.account}-{self.region}-{construct_id}-video-output".lower(),
            encryption=s3.BucketEncryption.KMS,
            bucket_key_enabled=True,
            enforce_ssl=True,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            versioned=True,
            encryption_key=shared_key,
            server_access_logs_bucket=logs_bucket,
            server_access_logs_prefix="output-bucket-logs/",
            removal_policy=RemovalPolicy.DESTROY,
            auto_delete_objects=True,
            lifecycle_rules=[
                s3.LifecycleRule(
                    expiration=Duration.days(90),
                    noncurrent_version_expiration=Duration.days(7),
                )
            ],
        )

        process_code_dir = os.path.join(os.path.dirname(__file__), "processing_job")
        processing_script_deployment = s3_deployment.BucketDeployment(
            self,
            "DeployProcessingJobCode",
            sources=[s3_deployment.Source.asset(process_code_dir)],
            destination_bucket=input_bucket,
            destination_key_prefix="scripts/",
        )

        sagemaker_role = iam.Role(
            self,
            "SageMakerRole",
            assumed_by=iam.ServicePrincipal("sagemaker.amazonaws.com"),
        )

        sagemaker_role.add_to_policy(
            iam.PolicyStatement(
                actions=[
                    "sagemaker:CreateProcessingJob",
                    "sagemaker:DescribeProcessingJob",
                ],
                resources=[
                    f"arn:aws:sagemaker:{Stack.of(self).region}:{Stack.of(self).account}:processing-job/*"
                ],
            )
        )

        sagemaker_role.add_to_policy(
            iam.PolicyStatement(
                actions=["cloudwatch:GetMetricData", "cloudwatch:ListMetrics"],
                resources=["*"],
            )
        )

        sagemaker_role.add_to_policy(
            iam.PolicyStatement(
                actions=[
                    "logs:CreateLogStream",
                    "logs:PutLogEvents",
                    "logs:CreateLogGroup",
                    "logs:DescribeLogStreams",
                ],
                resources=[
                    f"arn:aws:logs:{Stack.of(self).region}:{Stack.of(self).account}:log-group:/aws/sagemaker/ProcessingJobs:*",
                    f"arn:aws:logs:{Stack.of(self).region}:{Stack.of(self).account}:log-group:/aws/sagemaker/ProcessingJobs:*:log-stream:*",
                ],
            )
        )

        sagemaker_role.add_to_policy(
            iam.PolicyStatement(
                actions=["cloudwatch:PutMetricData"],
                resources=["*"],
                conditions={
                    "StringEquals": {
                        "cloudwatch:namespace": "/aws/sagemaker/ProcessingJobs"
                    }
                },
            )
        )

        input_bucket.grant_read(sagemaker_role)
        output_bucket.grant_write(sagemaker_role)

        shared_key.grant_encrypt_decrypt(sagemaker_role)

        # Static frontend hosting: private S3 bucket + CloudFront with OAC
        frontend_bucket = s3.Bucket(
            self,
            "FrontendBucket",
            bucket_name=f"{self.account}-{self.region}-{construct_id}-frontend".lower(),
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            server_access_logs_bucket=logs_bucket,
            server_access_logs_prefix="frontend-bucket-logs/",
            removal_policy=RemovalPolicy.DESTROY,
            auto_delete_objects=True,
        )

        frontend_distribution = cloudfront.Distribution(
            self,
            "FrontendDistribution",
            default_behavior=cloudfront.BehaviorOptions(
                origin=origins.S3BucketOrigin.with_origin_access_control(
                    frontend_bucket
                ),
                viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                cache_policy=cloudfront.CachePolicy.CACHING_OPTIMIZED,
            ),
            default_root_object="index.html",
            minimum_protocol_version=cloudfront.SecurityPolicyProtocol.TLS_V1_2_2021,
        )

        frontend_origin = f"https://{frontend_distribution.distribution_domain_name}"

        # Least-privilege Lambda functions for each API endpoint
        enhance_prompt_role = iam.Role(
            self,
            "EnhancePromptLambdaRole",
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "service-role/AWSLambdaBasicExecutionRole"
                )
            ],
        )
        enhance_prompt_role.add_to_policy(
            iam.PolicyStatement(
                actions=[
                    "bedrock:InvokeModel",
                    "bedrock:InvokeModelWithResponseStream",
                    "aws-marketplace:ViewSubscriptions",
                    "aws-marketplace:Subscribe",
                ],
                resources=["*"],
            )
        )

        enhance_prompt_fn = lambda_.Function(
            self,
            "EnhancePromptFunction",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.handler",
            code=lambda_.Code.from_asset(os.path.join(backend_dir, "enhance_prompt")),
            role=enhance_prompt_role,
            memory_size=256,
            timeout=Duration.seconds(30),
            environment={
                "BEDROCK_REGION": "us-east-1",
                "BEDROCK_MODEL_ID": "us.anthropic.claude-sonnet-4-6",
                "ALLOWED_ORIGIN": frontend_origin,
            },
        )

        generate_video_role = iam.Role(
            self,
            "GenerateVideoLambdaRole",
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "service-role/AWSLambdaBasicExecutionRole"
                )
            ],
        )
        input_bucket.grant_write(generate_video_role)
        shared_key.grant_encrypt_decrypt(generate_video_role)
        generate_video_role.add_to_policy(
            iam.PolicyStatement(
                actions=["sagemaker:CreateProcessingJob"],
                resources=["arn:aws:sagemaker:*:*:processing-job/*"],
            )
        )
        generate_video_role.add_to_policy(
            iam.PolicyStatement(
                actions=["iam:PassRole"],
                resources=[sagemaker_role.role_arn],
            )
        )

        generate_video_fn = lambda_.Function(
            self,
            "GenerateVideoFunction",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.handler",
            code=lambda_.Code.from_asset(os.path.join(backend_dir, "generate_video")),
            role=generate_video_role,
            memory_size=512,
            timeout=Duration.seconds(30),
            environment={
                "INPUT_BUCKET_NAME": input_bucket.bucket_name,
                "OUTPUT_BUCKET_NAME": output_bucket.bucket_name,
                "SAGEMAKER_ROLE_ARN": sagemaker_role.role_arn,
                "ALLOWED_ORIGIN": frontend_origin,
            },
        )

        job_status_role = iam.Role(
            self,
            "JobStatusLambdaRole",
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "service-role/AWSLambdaBasicExecutionRole"
                )
            ],
        )
        input_bucket.grant_read(job_status_role)
        output_bucket.grant_read(job_status_role)
        shared_key.grant_decrypt(job_status_role)
        job_status_role.add_to_policy(
            iam.PolicyStatement(
                actions=["sagemaker:DescribeProcessingJob"],
                resources=["arn:aws:sagemaker:*:*:processing-job/*"],
            )
        )
        job_status_role.add_to_policy(
            iam.PolicyStatement(
                actions=["sagemaker:ListProcessingJobs"],
                resources=["*"],
            )
        )
        job_status_role.add_to_policy(
            iam.PolicyStatement(
                actions=["cloudwatch:GetMetricData"],
                resources=["*"],
            )
        )

        job_status_fn = lambda_.Function(
            self,
            "JobStatusFunction",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.handler",
            code=lambda_.Code.from_asset(os.path.join(backend_dir, "job_status")),
            role=job_status_role,
            memory_size=256,
            timeout=Duration.seconds(15),
            environment={
                "INPUT_BUCKET_NAME": input_bucket.bucket_name,
                "OUTPUT_BUCKET_NAME": output_bucket.bucket_name,
                "ALLOWED_ORIGIN": frontend_origin,
            },
        )

        google_secret_arn = (
            self.node.try_get_context("google_secret_arn")
            or os.environ.get("GOOGLE_SECRET_ARN")
        )
        if not google_secret_arn:
            raise ValueError(
                "Missing Google OAuth secret ARN. Provide -c google_secret_arn=arn:aws:secretsmanager:... "
                "(or set GOOGLE_SECRET_ARN)."
            )

        allowed_emails_ctx = (
            self.node.try_get_context("allowed_emails")
            or os.environ.get("ALLOWED_EMAILS")
        )
        allowed_emails: list[str] = []
        if allowed_emails_ctx:
            if isinstance(allowed_emails_ctx, str):
                trimmed = allowed_emails_ctx.strip()
                if trimmed.startswith("["):
                    parsed = ast.literal_eval(trimmed)
                    allowed_emails = [str(e).strip().lower() for e in parsed if str(e).strip()]
                else:
                    allowed_emails = [e.strip().lower() for e in trimmed.split(",") if e.strip()]
            elif isinstance(allowed_emails_ctx, (list, tuple)):
                allowed_emails = [str(e).strip().lower() for e in allowed_emails_ctx if str(e).strip()]

        # Cognito User Pool with Google Identity Provider
        user_pool = cognito.UserPool(
            self,
            "VideoGenUserPool",
            user_pool_name=f"{construct_id}-users",
            self_sign_up_enabled=False,
            sign_in_aliases=cognito.SignInAliases(email=True),
            auto_verify=cognito.AutoVerifiedAttrs(email=True),
            password_policy=cognito.PasswordPolicy(
                min_length=8,
                require_lowercase=True,
                require_uppercase=True,
                require_digits=True,
                require_symbols=True,
            ),
            removal_policy=RemovalPolicy.DESTROY,
        )

        if allowed_emails:
            pre_signup_fn = lambda_.Function(
                self,
                "PreSignUpAllowlistFunction",
                runtime=lambda_.Runtime.PYTHON_3_12,
                handler="handler.handler",
                code=lambda_.Code.from_asset(os.path.join(backend_dir, "pre_signup")),
                memory_size=128,
                timeout=Duration.seconds(5),
                environment={
                    "ALLOWED_EMAILS": ",".join(allowed_emails),
                },
            )
            user_pool.add_trigger(
                cognito.UserPoolOperation.PRE_SIGN_UP, pre_signup_fn
            )

        cognito_domain = user_pool.add_domain(
            "VideoGenCognitoDomain",
            cognito_domain=cognito.CognitoDomainOptions(
                domain_prefix=f"vidgen-{self.account}-{self.region}".lower(),
            ),
        )

        # Custom resource reads nested {"web": {"client_id", "client_secret"}} from Secrets Manager
        # directly at deploy time without exposing credentials in CloudFormation templates.
        google_idp_role = iam.Role(
            self,
            "GoogleIdpSyncLambdaRole",
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "service-role/AWSLambdaBasicExecutionRole"
                )
            ],
        )
        google_idp_role.add_to_policy(
            iam.PolicyStatement(
                actions=["secretsmanager:GetSecretValue"],
                resources=[google_secret_arn, f"{google_secret_arn}-*"],
            )
        )
        google_idp_role.add_to_policy(
            iam.PolicyStatement(
                actions=[
                    "cognito-idp:CreateIdentityProvider",
                    "cognito-idp:UpdateIdentityProvider",
                    "cognito-idp:DeleteIdentityProvider",
                    "cognito-idp:DescribeIdentityProvider",
                ],
                resources=[user_pool.user_pool_arn],
            )
        )

        google_idp_fn = lambda_.Function(
            self,
            "GoogleIdpSyncFunction",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.handler",
            code=lambda_.Code.from_asset(os.path.join(backend_dir, "google_idp")),
            role=google_idp_role,
            memory_size=128,
            timeout=Duration.seconds(30),
        )

        google_idp_provider = cr.Provider(
            self,
            "GoogleIdpProvider",
            on_event_handler=google_idp_fn,
        )

        google_provider = CustomResource(
            self,
            "GoogleIdentityProvider",
            service_token=google_idp_provider.service_token,
            properties={
                "UserPoolId": user_pool.user_pool_id,
                "SecretArn": google_secret_arn,
            },
        )

        user_pool_client = user_pool.add_client(
            "VideoGenWebClient",
            generate_secret=False,
            supported_identity_providers=[
                cognito.UserPoolClientIdentityProvider.GOOGLE,
            ],
            o_auth=cognito.OAuthSettings(
                flows=cognito.OAuthFlows(authorization_code_grant=True),
                scopes=[
                    cognito.OAuthScope.OPENID,
                    cognito.OAuthScope.EMAIL,
                    cognito.OAuthScope.PROFILE,
                ],
                callback_urls=[f"{frontend_origin}/"],
                logout_urls=[f"{frontend_origin}/"],
            ),
            prevent_user_existence_errors=True,
        )
        user_pool_client.node.add_dependency(google_provider)

        api_access_log_group = logs.LogGroup(
            self,
            "ApiGatewayAccessLogs",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=RemovalPolicy.DESTROY,
            encryption_key=shared_key,
        )

        api = apigateway.RestApi(
            self,
            "VideoGenApi",
            rest_api_name="VideoGenerationApi",
            cloud_watch_role=True,
            default_cors_preflight_options=apigateway.CorsOptions(
                allow_origins=[frontend_origin],
                allow_methods=["GET", "POST", "OPTIONS"],
                allow_headers=["Content-Type", "Authorization"],
            ),
            deploy_options=apigateway.StageOptions(
                stage_name="prod",
                access_log_destination=apigateway.LogGroupLogDestination(
                    api_access_log_group
                ),
                access_log_format=apigateway.AccessLogFormat.clf(),
                logging_level=apigateway.MethodLoggingLevel.INFO,
                data_trace_enabled=False,
            ),
        )

        api_account = api.node.try_find_child("Account")
        if api_account:
            api.deployment_stage.node.add_dependency(api_account)

        # Return CORS headers on API Gateway 4xx/5xx responses (e.g. 401 Unauthorized)
        api.add_gateway_response(
            "Default4xxCors",
            type=apigateway.ResponseType.DEFAULT_4_XX,
            response_headers={
                "Access-Control-Allow-Origin": f"'{frontend_origin}'",
                "Access-Control-Allow-Headers": "'Content-Type,Authorization'",
            },
        )
        api.add_gateway_response(
            "Default5xxCors",
            type=apigateway.ResponseType.DEFAULT_5_XX,
            response_headers={
                "Access-Control-Allow-Origin": f"'{frontend_origin}'",
                "Access-Control-Allow-Headers": "'Content-Type,Authorization'",
            },
        )

        cognito_authorizer = apigateway.CognitoUserPoolsAuthorizer(
            self,
            "CognitoAuthorizer",
            cognito_user_pools=[user_pool],
        )

        request_validator = apigateway.RequestValidator(
            self,
            "ApiRequestValidator",
            rest_api=api,
            validate_request_body=True,
            validate_request_parameters=True,
        )

        prompt_model = api.add_model(
            "EnhancePromptRequestModel",
            content_type="application/json",
            schema=apigateway.JsonSchema(
                schema=apigateway.JsonSchemaVersion.DRAFT4,
                type=apigateway.JsonSchemaType.OBJECT,
                required=["prompt"],
                properties={
                    "prompt": apigateway.JsonSchema(
                        type=apigateway.JsonSchemaType.STRING,
                        min_length=1,
                    )
                },
            ),
        )

        generate_model = api.add_model(
            "GenerateVideoRequestModel",
            content_type="application/json",
            schema=apigateway.JsonSchema(
                schema=apigateway.JsonSchemaVersion.DRAFT4,
                type=apigateway.JsonSchemaType.OBJECT,
                required=["prompt"],
                properties={
                    "prompt": apigateway.JsonSchema(
                        type=apigateway.JsonSchemaType.STRING,
                        min_length=1,
                    ),
                    "instance_type": apigateway.JsonSchema(
                        type=apigateway.JsonSchemaType.STRING,
                        enum=[
                            "ml.g6e.xlarge",
                            "ml.g5.4xlarge",
                            "ml.g5.2xlarge",
                            "ml.g6e.2xlarge",
                            "ml.g6.4xlarge",
                        ],
                    ),
                    "image_base64": apigateway.JsonSchema(
                        type=apigateway.JsonSchemaType.STRING,
                    ),
                    "image_filename": apigateway.JsonSchema(
                        type=apigateway.JsonSchemaType.STRING,
                    ),
                },
            ),
        )

        # Separate REST API endpoints protected by Cognito Authorizer
        enhance_resource = api.root.add_resource("enhance-prompt")
        enhance_resource.add_method(
            "POST",
            apigateway.LambdaIntegration(enhance_prompt_fn),
            authorizer=cognito_authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
            request_validator=request_validator,
            request_models={"application/json": prompt_model},
        )

        generate_resource = api.root.add_resource("generate")
        generate_resource.add_method(
            "POST",
            apigateway.LambdaIntegration(generate_video_fn),
            authorizer=cognito_authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
            request_validator=request_validator,
            request_models={"application/json": generate_model},
        )

        jobs_resource = api.root.add_resource("jobs")
        jobs_resource.add_method(
            "GET",
            apigateway.LambdaIntegration(job_status_fn),
            authorizer=cognito_authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
            request_validator=request_validator,
        )

        job_item_resource = jobs_resource.add_resource("{job_name}")
        job_item_resource.add_method(
            "GET",
            apigateway.LambdaIntegration(job_status_fn),
            authorizer=cognito_authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
            request_validator=request_validator,
            request_parameters={"method.request.path.job_name": True},
        )

        # Deploy static frontend + generated config.json with API & Cognito settings
        s3_deployment.BucketDeployment(
            self,
            "DeployFrontend",
            sources=[
                s3_deployment.Source.asset(frontend_dir),
                s3_deployment.Source.json_data(
                    "config.json",
                    {
                        "apiUrl": api.url.rstrip("/"),
                        "cognitoDomain": cognito_domain.base_url(),
                        "cognitoClientId": user_pool_client.user_pool_client_id,
                        "redirectUri": f"{frontend_origin}/",
                    },
                ),
            ],
            destination_bucket=frontend_bucket,
            distribution=frontend_distribution,
            distribution_paths=["/*"],
        )

        CfnOutput(self, "FrontendURL", value=frontend_origin)
        CfnOutput(self, "ApiURL", value=api.url)
        CfnOutput(self, "CognitoUserPoolId", value=user_pool.user_pool_id)
        CfnOutput(
            self,
            "GoogleAuthorizedRedirectURI",
            value=f"{cognito_domain.base_url()}/oauth2/idpresponse",
        )
        CfnOutput(
            self,
            "GoogleAuthorizedOrigin",
            value=cognito_domain.base_url(),
        )
        CfnOutput(self, "InputBucketName", value=input_bucket.bucket_name)
        CfnOutput(self, "OutputBucketName", value=output_bucket.bucket_name)
