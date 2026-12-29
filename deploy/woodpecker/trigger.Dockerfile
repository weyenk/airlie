FROM python:3.12-slim-bookworm
WORKDIR /trigger
COPY trigger.py .
CMD ["python", "trigger.py"]
