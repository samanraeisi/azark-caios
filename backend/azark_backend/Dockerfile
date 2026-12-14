# Use a lightweight Python 3.12 image for production
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

# Prevent Python from writing .pyc files to disk
ENV PYTHONDONTWRITEBYTECODE=1
# Ensure stdout and stderr are not buffered to allow real-time logging
ENV PYTHONUNBUFFERED=1

# Define the environment variable for ChromaDB's persistence directory
# This ensures the DB writes to the mounted volume rather than the container layer
ENV CHROMA_DB_DIR=/app/azark_data/vector_db

# Set the working directory
WORKDIR /app

# Install system dependencies required for building Python packages (e.g., ChromaDB dependencies)
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

# Copy requirements and install dependencies
COPY requirements.lock .
RUN pip install --no-cache-dir --require-hashes --extra-index-url https://download.pytorch.org/whl/cpu -r requirements.lock

# Copy the application source code
COPY . .

# Expose the internal port for the FastAPI server
EXPOSE 8000

# Executing FastAPI from api.server instead of main
# Execute the FastAPI application via Uvicorn
CMD ["uvicorn", "api.server:app", "--host", "0.0.0.0", "--port", "8000"]
