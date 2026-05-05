# FAA Cron on AWS Lambda

This project downloads FAA registry data, transforms it, and serves it over an API using AWS Lambda, API Gateway, and S3 with AWS SAM.

## Architecture

- `FAADownloader` Lambda downloads `ReleasableAircraft.zip` from FAA and uploads extracted files under `data/extracted/...`.
- `FAATransformer` Lambda reads the latest extracted files and uploads cleaned CSV output under `data/transformed/...`.
- `FAADataApi` Lambda serves API data from the latest transformed CSV.
- API endpoints:
  - `GET /aircrafts`
  - `GET /aircrafts/{id}`
  - `GET /search?q=...`

Infrastructure is defined in [template.yaml](template.yaml).

## Prerequisites

- AWS account with deployment permissions
- AWS CLI configured
- AWS SAM CLI installed
- Python 3.11 locally

```bash
aws configure
sam --version
```

## Deploy

From the project root:

```bash
sam build
sam deploy --guided
```

Recommended guided values:

- Stack name: `faa-cron`
- AWS Region: your target region
- Parameter `S3BucketName`: globally unique bucket name
- Confirm changeset: `Y`
- Save arguments to `samconfig.toml`: `Y`

After first deploy:

```bash
sam build
sam deploy
```

## CI/CD Deployment (GitHub Actions)

This repository includes a deployment workflow at [.github/workflows/deploy.yml](.github/workflows/deploy.yml).

Triggers:

- Push to `main`
- Manual run from GitHub Actions (`workflow_dispatch`)

### Required GitHub Secrets

Add these repository secrets in GitHub:

- `AWS_ROLE_TO_ASSUME`: IAM role ARN that GitHub Actions will assume via OIDC
- `AWS_REGION`: AWS region (for example `us-east-1`)
- `S3_BUCKET_NAME`: globally unique bucket name passed to `S3BucketName`

### One-Time AWS OIDC Setup

1. Create or confirm IAM OIDC provider for GitHub: `token.actions.githubusercontent.com`.

1. Create an IAM role trusted by GitHub Actions with:

- Trusted principal: GitHub OIDC provider
- Subject condition restricted to your repo and branch

1. Attach permissions for deployment:

- CloudFormation
- Lambda
- IAM (role creation/passrole as needed by stack)
- API Gateway
- S3

1. Save that role ARN as `AWS_ROLE_TO_ASSUME` secret.

### Deploy via CI/CD

- Automatic: push commits to `main`.
- Manual: run `Deploy AWS SAM` workflow from the Actions tab.

## Run Data Pipeline

1. Invoke downloader.

```bash
aws lambda invoke \
  --function-name <FAADownloaderFunctionName> \
  --payload '{}' \
  --cli-binary-format raw-in-base64-out \
  /tmp/downloader-response.json
cat /tmp/downloader-response.json
```

1. Invoke transformer.

```bash
aws lambda invoke \
  --function-name <FAATransformerFunctionName> \
  --payload '{}' \
  --cli-binary-format raw-in-base64-out \
  /tmp/transformer-response.json
cat /tmp/transformer-response.json
```

1. Query the API.

```bash
curl "<ApiGatewayUrl>?page=1&page_size=20"
curl "<ApiGatewayUrl>/N12345"
curl "https://<api-id>.execute-api.<region>.amazonaws.com/Prod/search?q=boeing"
```

`ApiGatewayUrl` output points to `/aircrafts`; use the same API base for `/search`.

## Useful Outputs

```bash
aws cloudformation describe-stacks \
  --stack-name faa-cron \
  --query 'Stacks[0].Outputs'
```

## Local Testing

```bash
sam local start-api
```

Then in another terminal, test the API:

```bash
curl "http://localhost:3000/aircrafts?page=1&page_size=20"
curl "http://localhost:3000/search?q=boeing"
```

## Operational Recommendations

- Add EventBridge schedules for downloader and transformer if you need automation.
- Keep higher timeout for download and transform functions (already set to 900 seconds).
- Monitor CloudWatch logs for each function.
- If query volume grows, move API reads from CSV-in-memory to a queryable store.
