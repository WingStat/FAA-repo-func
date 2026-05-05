<!-- markdownlint-disable MD032 MD033 -->

# AWS Fresh Account Runbook for FAA Cron

This guide documents everything from zero to production for the current project state.

Scope:

- Fresh AWS account
- Existing project code in this repository
- Manual deployment and CI/CD deployment
- Operations, troubleshooting, rollback, and cleanup

## 1. Current Project State

Infrastructure is defined in [template.yaml](../template.yaml):

- S3 bucket for FAA source and transformed data
- 3 Lambda functions:
  - FAADownloader
  - FAATransformer
  - FAADataApi
- API Gateway routes:
  - GET /aircrafts
  - GET /aircrafts/{id}
  - GET /search

CI/CD workflow is defined in [.github/workflows/deploy.yml](../.github/workflows/deploy.yml).

Runtime environment examples are in [.env.example](../.env.example).

## 2. Prerequisites on Your Local Machine

Install tools:

- AWS CLI v2
- AWS SAM CLI
- Python 3.11
- Git

Verify installation:

```bash
aws --version
sam --version
python3 --version
git --version
```

## 3. Bootstrap a Fresh AWS Account

### 3.1 Choose Region

Pick one primary region, for example:

- us-east-1

Use the same region consistently in local deploy and CI/CD secrets.

### 3.2 Create an IAM Admin User (if needed)

If you are using root for first login, create a dedicated IAM user for daily work.
Grant AdministratorAccess temporarily while bootstrapping. Later, reduce scope.

### 3.3 Configure Local AWS CLI

```bash
aws configure
```

Set:

- AWS Access Key ID
- AWS Secret Access Key
- Default region name
- Default output format (json)

Validate identity:

```bash
aws sts get-caller-identity
```

## 4. Manual First Deployment (Recommended First Run)

From repository root:

```bash
sam build
sam deploy --guided
```

Recommended guided values:

- Stack Name: faa-cron
- AWS Region: your chosen region
- Parameter S3BucketName: globally unique value (example: faa-registry-data-yourname-001)
- Confirm changes before deploy: Y
- Allow SAM CLI IAM role creation: Y
- Save settings to samconfig.toml: Y

After first deploy:

```bash
sam build
sam deploy
```

## 5. Verify Deployment Outputs

```bash
aws cloudformation describe-stacks \
  --stack-name faa-cron \
  --query "Stacks[0].Outputs"
```

Capture these outputs:

- FAADataBucketName
- FAADownloaderFunction
- FAATransformerFunction
- FAADataApiFunction
- ApiGatewayUrl

## 6. Run the Data Pipeline End-to-End

### 6.1 Invoke Downloader

```bash
aws lambda invoke \
  --function-name <FAADownloaderFunctionName> \
  --payload '{}' \
  --cli-binary-format raw-in-base64-out \
  /tmp/downloader-response.json
cat /tmp/downloader-response.json
```

### 6.2 Invoke Transformer

```bash
aws lambda invoke \
  --function-name <FAATransformerFunctionName> \
  --payload '{}' \
  --cli-binary-format raw-in-base64-out \
  /tmp/transformer-response.json
cat /tmp/transformer-response.json
```

### 6.3 Test API

```bash
curl "<ApiGatewayUrl>?page=1&page_size=20"
curl "<ApiGatewayUrl>/N12345"
```

Search endpoint base URL example:

```bash
curl "https://<api-id>.execute-api.<region>.amazonaws.com/Prod/search?q=boeing"
```

## 7. CI/CD Setup (GitHub Actions)

Workflow file: [.github/workflows/deploy.yml](../.github/workflows/deploy.yml)

Trigger behavior:

- Push to main
- Manual workflow_dispatch

### 7.1 Create GitHub OIDC Provider in AWS

If not already present, create IAM OIDC provider for:

- token.actions.githubusercontent.com
- Audience: sts.amazonaws.com

### 7.2 Create Deploy Role for GitHub Actions

Create IAM role trusted by GitHub OIDC with trust policy conditions that restrict:

- repository owner/name
- branch (main)

Example trust policy template:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Principal": {
        "Federated": "arn:aws:iam::<ACCOUNT_ID>:oidc-provider/token.actions.githubusercontent.com"
      },
      "Action": "sts:AssumeRoleWithWebIdentity",
      "Condition": {
        "StringEquals": {
          "token.actions.githubusercontent.com:aud": "sts.amazonaws.com"
        },
        "StringLike": {
          "token.actions.githubusercontent.com:sub": "repo:<OWNER>/<REPO>:ref:refs/heads/main"
        }
      }
    }
  ]
}
```

### 7.3 Attach Permissions to GitHub Deploy Role

Minimum service scope typically needed by this stack:

- cloudformation:\*
- lambda:\*
- iam:\* (or tighter passrole/create permissions required by deployment)
- apigateway:\*
- s3:\*
- logs:\*

For first setup, broader permissions are acceptable; tighten after successful baseline deployment.

### 7.4 Add GitHub Repository Secrets

In GitHub repository settings, add:

- AWS_ROLE_TO_ASSUME
- AWS_REGION
- S3_BUCKET_NAME

### 7.5 Run CI/CD Deploy

Option A (automatic):

- Push to main

Option B (manual):

- GitHub Actions tab
- Run workflow: Deploy AWS SAM

## 8. Environment Variables and Secrets Clarification

- [.env.example](../.env.example) is for local development and reference.
- CI/CD workflow currently needs only:
  - AWS_ROLE_TO_ASSUME
  - AWS_REGION
  - S3_BUCKET_NAME
- Runtime Lambda environment variables are set in [template.yaml](../template.yaml).

## 9. Day-2 Operations

### 9.1 Logs

View logs per function in CloudWatch Log Groups:

- /aws/lambda/<function-name>

Useful command:

```bash
aws logs tail /aws/lambda/<function-name> --follow
```

### 9.2 Health Checks

Basic checks:

- Downloader succeeds
- Transformer writes latest CSV into transformed prefix
- API returns HTTP 200 on /aircrafts

### 9.3 Suggested Automation

Add EventBridge schedules:

- Daily downloader run
- Transformer run after downloader (or orchestrate with Step Functions)

## 10. Rollback and Recovery

### 10.1 Application Rollback

If a bad deployment occurs:

- Revert commit in main
- Push revert
- CI/CD redeploys previous stable template/code

### 10.2 CloudFormation Rollback

Use CloudFormation console stack events to identify failed resource.
Fix and redeploy.

## 11. Cost Awareness for Fresh Accounts

Main cost drivers in this architecture:

- Lambda execution time (downloader/transformer are 15-minute max timeout configured)
- S3 storage
- API Gateway requests
- CloudWatch logs

Recommended controls:

- Set AWS Budgets alerts early
- Set CloudWatch log retention for Lambda log groups

## 12. Security Baseline Checklist

- Do not use root account for daily operations
- Enable MFA on root and admin users
- Restrict GitHub OIDC trust policy to exact repo and main branch
- Keep bucket private (already configured in template)
- Rotate/avoid long-lived credentials (prefer OIDC)

## 13. Cleanup (Full Teardown)

Delete stack:

```bash
sam delete --stack-name faa-cron
```

If stack deletion fails due to non-empty bucket:

```bash
aws s3 rm s3://<bucket-name> --recursive
sam delete --stack-name faa-cron
```

Then optionally remove:

- OIDC deploy role
- OIDC provider (only if unused by other repos)

## 14. Known Project-Specific Notes

- Folder name is lamda_scripts (spelling in repo). Do not rename unless you also update template CodeUri and handlers.
- API path in stack output points to /aircrafts. Search endpoint uses same API base with /search path.

