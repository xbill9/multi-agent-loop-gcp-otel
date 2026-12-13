#!/bin/bash

set -e

SCRIPT_DIR=$( cd -- "$( dirname -- "${BASH_SOURCE[0]}" )" &> /dev/null && pwd )
cd "${SCRIPT_DIR}"

if [ -f ".env" ]; then
  source .env
fi

if [[ "${GOOGLE_CLOUD_PROJECT}" == "" ]]; then
  GOOGLE_CLOUD_PROJECT=$(gcloud config get-value project -q)
fi
if [[ "${GOOGLE_CLOUD_PROJECT}" == "" ]]; then
  echo "ERROR: Run 'gcloud config set project' command to set active project, or set GOOGLE_CLOUD_PROJECT environment variable."
  exit 1
fi

REGION="${GOOGLE_CLOUD_LOCATION}"
if [[ "${REGION}" == "global" ]]; then
  echo "GOOGLE_CLOUD_LOCATION is set to 'global'. Getting a default location for Cloud Run."
  REGION=""
fi

if [[ "${REGION}" == "" ]]; then
  REGION=$(gcloud config get-value compute/region -q)
  if [[ "${REGION}" == "" ]]; then
    REGION="us-central1"
    echo "WARNING: Cannot get a configured compute region. Defaulting to ${REGION}."
  fi
fi
# Service names carry a prefix so this deploy sits beside the original
# multi-agent-loop services in the same project instead of replacing them.
PREFIX="${PREFIX-otel-}"
# OTEL_TRACES_SAMPLER=always_on: Cloud Run's front end samples at most one request
# every 10 seconds per instance and passes that decision on in traceparent. The
# OpenTelemetry default (parentbased_always_on) follows it, so a service whose
# request Cloud Run did not sample records no spans and the trace has a hole.
# --no-cpu-throttling: the OpenTelemetry exporters send spans, logs and metrics
# from background threads. With CPU throttled between requests, a service's last
# batch waits for its next request.
echo "Using project ${GOOGLE_CLOUD_PROJECT}."
echo "Using compute region ${REGION}."

gcloud run deploy ${PREFIX}researcher \
  --source agents/researcher \
  --project $GOOGLE_CLOUD_PROJECT \
  --region $REGION \
  --no-cpu-throttling \
  --no-allow-unauthenticated \
  --set-env-vars GOOGLE_CLOUD_PROJECT="${GOOGLE_CLOUD_PROJECT}" \
  --set-env-vars OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=cloudrun \
  --set-env-vars OTEL_TRACES_SAMPLER=always_on \
  --set-env-vars GOOGLE_GENAI_USE_VERTEXAI="true"
RESEARCHER_URL=$(gcloud run services describe ${PREFIX}researcher --project $GOOGLE_CLOUD_PROJECT --region $REGION --format='value(status.url)')

gcloud run deploy ${PREFIX}content-builder \
  --source agents/content_builder \
  --project $GOOGLE_CLOUD_PROJECT \
  --region $REGION \
  --no-cpu-throttling \
  --no-allow-unauthenticated \
  --set-env-vars GOOGLE_CLOUD_PROJECT="${GOOGLE_CLOUD_PROJECT}" \
  --set-env-vars OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=cloudrun \
  --set-env-vars OTEL_TRACES_SAMPLER=always_on \
  --set-env-vars GOOGLE_GENAI_USE_VERTEXAI="true"
CONTENT_BUILDER_URL=$(gcloud run services describe ${PREFIX}content-builder --project $GOOGLE_CLOUD_PROJECT --region $REGION --format='value(status.url)')

gcloud run deploy ${PREFIX}judge \
  --source agents/judge \
  --project $GOOGLE_CLOUD_PROJECT \
  --region $REGION \
  --no-cpu-throttling \
  --no-allow-unauthenticated \
  --set-env-vars GOOGLE_CLOUD_PROJECT="${GOOGLE_CLOUD_PROJECT}" \
  --set-env-vars OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=cloudrun \
  --set-env-vars OTEL_TRACES_SAMPLER=always_on \
  --set-env-vars GOOGLE_GENAI_USE_VERTEXAI="true"
JUDGE_URL=$(gcloud run services describe ${PREFIX}judge --project $GOOGLE_CLOUD_PROJECT --region $REGION --format='value(status.url)')

gcloud run deploy ${PREFIX}orchestrator \
  --source agents/orchestrator \
  --project $GOOGLE_CLOUD_PROJECT \
  --region $REGION \
  --no-cpu-throttling \
  --no-allow-unauthenticated \
  --set-env-vars RESEARCHER_AGENT_CARD_URL=$RESEARCHER_URL/a2a/agent/.well-known/agent-card.json \
  --set-env-vars JUDGE_AGENT_CARD_URL=$JUDGE_URL/a2a/agent/.well-known/agent-card.json \
  --set-env-vars CONTENT_BUILDER_AGENT_CARD_URL=$CONTENT_BUILDER_URL/a2a/agent/.well-known/agent-card.json \
  --set-env-vars GOOGLE_CLOUD_PROJECT="${GOOGLE_CLOUD_PROJECT}" \
  --set-env-vars OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=cloudrun \
  --set-env-vars OTEL_TRACES_SAMPLER=always_on \
  --set-env-vars GOOGLE_GENAI_USE_VERTEXAI="true"
ORCHESTRATOR_URL=$(gcloud run services describe ${PREFIX}orchestrator --project $GOOGLE_CLOUD_PROJECT --region $REGION --format='value(status.url)')

gcloud run deploy ${PREFIX}course-creator \
  --source app \
  --project $GOOGLE_CLOUD_PROJECT \
  --region $REGION \
  --no-cpu-throttling \
  --allow-unauthenticated \
  --set-env-vars AGENT_SERVER_URL=$ORCHESTRATOR_URL \
  --set-env-vars GOOGLE_CLOUD_PROJECT="${GOOGLE_CLOUD_PROJECT}" \
  --set-env-vars OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=cloudrun \
  --set-env-vars OTEL_TRACES_SAMPLER=always_on
