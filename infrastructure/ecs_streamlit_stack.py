import ast
import os
from aws_cdk import (
    aws_apigateway as apigateway,
    aws_cloudfront as cloudfront,
    aws_cloudfront_origins as origins,
    aws_ec2 as ec2,
    aws_iam as iam,
    aws_kms as kms,
    aws_lambda as lambda_,
    aws_logs as logs,
    aws_s3 as s3,
    aws_s3_deployment as s3_deployment,
    CfnOutput,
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
                    reason="Access is restricted to specific client CIDRs via an API Gateway resource policy",
                ),
                NagPackSuppression(
                    id="AwsSolutions-APIG4",
                    reason="API access control is enforced via IP allowlist resource policy",
                ),
                NagPackSuppression(
                    id="AwsSolutions-COG4",
                    reason="API access control is enforced via IP allowlist resource policy rather than Cognito",
                ),
                NagPackSuppression(
                    id="AwsSolutions-CFR1",
                    reason="Geo restriction is not required for the static frontend; API access is IP-restricted",
                ),
                NagPackSuppression(
                    id="AwsSolutions-CFR2",
                    reason="WAF is not required for static S3 frontend assets; API access is IP-restricted",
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

        vpc = ec2.Vpc(
            self,
            "StreamlitVpc",
            max_azs=2,
            nat_gateways=1,
            subnet_configuration=[
                ec2.SubnetConfiguration(
                    name="Private",
                    subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS,
                    cidr_mask=24,
                ),
                ec2.SubnetConfiguration(
                    name="Public", subnet_type=ec2.SubnetType.PUBLIC, cidr_mask=24
                ),
            ],
        )

        flow_log_group = logs.LogGroup(
            self,
            "VPCFlowLogs",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=RemovalPolicy.DESTROY,
            encryption_key=shared_key,
        )

        vpc.add_flow_log(
            "FlowLog",
            destination=ec2.FlowLogDestination.to_cloud_watch_logs(flow_log_group),
        )

        security_group = ec2.SecurityGroup(
            self,
            "ServiceSecurityGroup",
            vpc=vpc,
            description="Security group for SageMaker processing jobs",
            allow_all_outbound=False,
        )

        security_group.add_egress_rule(
            ec2.Peer.any_ipv4(), ec2.Port.tcp(443), "Allow HTTPS outbound traffic"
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
                    "ec2:CreateNetworkInterface",
                    "ec2:CreateNetworkInterfacePermission",
                    "ec2:DeleteNetworkInterface",
                    "ec2:DeleteNetworkInterfacePermission",
                    "ec2:DescribeNetworkInterfaces",
                    "ec2:DescribeVpcs",
                    "ec2:DescribeDhcpOptions",
                    "ec2:DescribeSubnets",
                    "ec2:DescribeSecurityGroups",
                ],
                resources=["*"],
            )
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

        private_subnets = list(
            vpc.select_subnets(
                subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS
            ).subnet_ids
        )
        if len(self.availability_zones) >= 3:
            nat_gateway = vpc.public_subnets[0].node.try_find_child("NATGateway")
            if nat_gateway is not None:
                private_subnet_3 = ec2.PrivateSubnet(
                    self,
                    "PrivateSubnet3",
                    vpc_id=vpc.vpc_id,
                    availability_zone=self.availability_zones[2],
                    cidr_block="10.0.4.0/24",
                    map_public_ip_on_launch=False,
                )
                private_subnet_3.add_default_nat_route(nat_gateway.ref)
                private_subnets.append(private_subnet_3.subnet_id)
        subnet_ids_string = ",".join(private_subnets)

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
                "PROCESSING_JOB_VPC_SUBNETS": subnet_ids_string,
                "PROCESSING_JOB_SECURITY_GROUP_ID": security_group.security_group_id,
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
                "OUTPUT_BUCKET_NAME": output_bucket.bucket_name,
                "ALLOWED_ORIGIN": frontend_origin,
            },
        )

        allowed_ips_ctx = self.node.try_get_context("allowed_ips")
        if not allowed_ips_ctx:
            raise ValueError(
                "No IP address provided. Please specify 'allowed_ips' in the context."
            )

        ip_allow_ranges = (
            ast.literal_eval(allowed_ips_ctx)
            if isinstance(allowed_ips_ctx, str)
            else allowed_ips_ctx
        )

        if not ip_allow_ranges:
            raise ValueError(
                "No IP address provided. Please specify 'allowed_ips' in the context."
            )

        if isinstance(ip_allow_ranges, str):
            ip_allow_ranges = [ip_allow_ranges]

        if "0.0.0.0/0" in ip_allow_ranges:
            raise ValueError(
                "Wildcard IP (0.0.0.0/0) is not allowed. Please specify a specific IP address."
            )

        api_access_log_group = logs.LogGroup(
            self,
            "ApiGatewayAccessLogs",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=RemovalPolicy.DESTROY,
            encryption_key=shared_key,
        )

        api_resource_policy = iam.PolicyDocument(
            statements=[
                iam.PolicyStatement(
                    effect=iam.Effect.ALLOW,
                    principals=[iam.AnyPrincipal()],
                    actions=["execute-api:Invoke"],
                    resources=["execute-api:/*"],
                    conditions={
                        "IpAddress": {
                            "aws:SourceIp": ip_allow_ranges,
                        }
                    },
                )
            ]
        )

        api = apigateway.RestApi(
            self,
            "VideoGenApi",
            rest_api_name="VideoGenerationApi",
            cloud_watch_role=True,
            policy=api_resource_policy,
            default_cors_preflight_options=apigateway.CorsOptions(
                allow_origins=[frontend_origin],
                allow_methods=["GET", "POST", "OPTIONS"],
                allow_headers=["Content-Type"],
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

        # Return CORS headers on API Gateway 4xx/5xx responses (e.g. 403 IP deny)
        api.add_gateway_response(
            "Default4xxCors",
            type=apigateway.ResponseType.DEFAULT_4_XX,
            response_headers={
                "Access-Control-Allow-Origin": f"'{frontend_origin}'",
                "Access-Control-Allow-Headers": "'Content-Type'",
            },
        )
        api.add_gateway_response(
            "Default5xxCors",
            type=apigateway.ResponseType.DEFAULT_5_XX,
            response_headers={
                "Access-Control-Allow-Origin": f"'{frontend_origin}'",
                "Access-Control-Allow-Headers": "'Content-Type'",
            },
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

        # Separate REST API endpoints
        enhance_resource = api.root.add_resource("enhance-prompt")
        enhance_resource.add_method(
            "POST",
            apigateway.LambdaIntegration(enhance_prompt_fn),
            request_validator=request_validator,
            request_models={"application/json": prompt_model},
        )

        generate_resource = api.root.add_resource("generate")
        generate_resource.add_method(
            "POST",
            apigateway.LambdaIntegration(generate_video_fn),
            request_validator=request_validator,
            request_models={"application/json": generate_model},
        )

        jobs_resource = api.root.add_resource("jobs")
        jobs_resource.add_method(
            "GET",
            apigateway.LambdaIntegration(job_status_fn),
            request_validator=request_validator,
        )

        job_item_resource = jobs_resource.add_resource("{job_name}")
        job_item_resource.add_method(
            "GET",
            apigateway.LambdaIntegration(job_status_fn),
            request_validator=request_validator,
            request_parameters={"method.request.path.job_name": True},
        )

        # Deploy static frontend + generated config.json with API URL to S3
        s3_deployment.BucketDeployment(
            self,
            "DeployFrontend",
            sources=[
                s3_deployment.Source.asset(frontend_dir),
                s3_deployment.Source.json_data(
                    "config.json", {"apiUrl": api.url.rstrip("/")}
                ),
            ],
            destination_bucket=frontend_bucket,
            distribution=frontend_distribution,
            distribution_paths=["/*"],
        )

        CfnOutput(self, "FrontendURL", value=frontend_origin)
        CfnOutput(self, "ApiURL", value=api.url)
        CfnOutput(self, "InputBucketName", value=input_bucket.bucket_name)
        CfnOutput(self, "OutputBucketName", value=output_bucket.bucket_name)
