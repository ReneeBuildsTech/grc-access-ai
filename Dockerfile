FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Default entrypoint runs the Flask dashboard. The certifier Job overrides
# `command` to invoke launch_campaign() instead — same image, two roles.
EXPOSE 5001
CMD ["python3", "dashboard/app.py"]
