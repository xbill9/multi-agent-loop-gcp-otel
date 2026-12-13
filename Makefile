# The ADK course creator (researcher, judge, content builder, orchestrator over A2A)
# instrumented with OpenTelemetry: Cloud Trace, Cloud Logging, Cloud Monitoring. Runs on the active python3; Gemini through Vertex AI.

TOPIC ?= Curling

.PHONY: all help install lint run down ask trace demo dashboard viewer logs deploy url clean

all: help

help:
	@echo "make install   pip install the requirements into the python3 on PATH"
	@echo "make lint      ruff, errors only"
	@echo "make run       start the five services in the background (UI on :8000), telemetry to Google Cloud"
	@echo "make down      stop them"
	@echo "make ask       send TOPIC=$(TOPIC) to the running app and print what streams back"
	@echo "make trace     the newest run's trace from Cloud Trace, counted by service and operation"
	@echo "make demo      send TOPIC=$(TOPIC), wait for its trace, print the waterfall, tokens, logs and links"
	@echo "make dashboard create or update the Cloud Monitoring dashboard (observe/dashboard.json)"
	@echo "make viewer    local telemetry viewer on http://localhost:8080: run a topic, trace, logs, metrics"
	@echo "make logs      tail the service logs"
	@echo "make deploy    deploy the five services to Cloud Run"
	@echo "make url       print the deployed web app's URL"
	@echo "make clean     remove .run, __pycache__ and .ruff_cache"

install:
	python3 -m pip install -r requirements.txt

lint:
	ruff check --select E9,F --ignore F401,F541 .
	@echo "lint OK"

run:
	./run_local.sh up

down:
	./run_local.sh down

ask:
	./ask.sh http://localhost:8000 "$(TOPIC)"

trace:
	python3 scripts/last_trace.py --tree

demo:
	python3 -m observe.demo --topic "$(TOPIC)"

dashboard:
	python3 -m observe.dashboard

viewer:
	python3 -m observe.server

logs:
	tail -n 20 .run/*.log

deploy:
	./deploy.sh

url:
	@gcloud run services describe otel-course-creator --project $${GOOGLE_CLOUD_PROJECT:-$$(gcloud config get-value project -q)} --region $${REGION:-us-central1} --format='value(status.url)'

clean:
	rm -rf .run .ruff_cache
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
