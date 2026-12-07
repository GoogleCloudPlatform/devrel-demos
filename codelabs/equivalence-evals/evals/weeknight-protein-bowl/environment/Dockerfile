FROM python:3.12-slim

WORKDIR /app

COPY seed_db.py db.py recipe_card.py /app/
RUN python3 /app/seed_db.py && rm /app/seed_db.py
