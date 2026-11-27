# OCR worker image for AWS Lambda.
# Lambda's managed Python runtime does not include Tesseract, so we ship our own
# environment as a container image (stored in Amazon ECR).
FROM --platform=linux/amd64 python:3.12-slim

# Tesseract OCR engine + English and Hindi language data
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       tesseract-ocr tesseract-ocr-eng tesseract-ocr-hin \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /var/task

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py ocr.py analyze.py ./

# awslambdaric (Lambda Runtime Interface Client) connects this container to the
# Lambda service and calls app.lambda_handler for each SQS batch.
ENTRYPOINT ["python", "-m", "awslambdaric"]
CMD ["app.lambda_handler"]
