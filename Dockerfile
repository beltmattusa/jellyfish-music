FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1
WORKDIR /app

COPY app/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/*.py ./

RUN useradd -r -u 1000 music
USER music

ENTRYPOINT ["python", "music.py"]
CMD ["watch"]
