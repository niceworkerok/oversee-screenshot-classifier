# Lambda container image for the classification pipeline
# (specs/aws-pipeline/design.md section 3.5, task A-09).
#
# Build from server/ai, so the package and aws/ are both in the context:
#   docker build --platform linux/amd64 -f aws/Dockerfile -t oversee-classifier .
FROM public.ecr.aws/lambda/python:3.12

# CPU-only torch first; the default Linux wheel includes CUDA and is several GB.
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu

COPY pyproject.toml README.md /build/
COPY screen_classifier /build/screen_classifier
RUN pip install --no-cache-dir /build && rm -rf /build

# Bake the pinned model into the image (FR-A9). The build needs internet; the Lambda does not.
ENV HF_HOME=/opt/hf
RUN python -m screen_classifier --download

# The handler modules import each other as aws.events and aws.callback, so they
# are copied as the aws package rather than flat into the task root.
COPY aws/handler.py aws/events.py aws/callback.py ${LAMBDA_TASK_ROOT}/aws/
ENV HF_HUB_OFFLINE=1
CMD ["aws.handler.handler"]
