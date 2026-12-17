FROM python:3.11-slim

# FFmpeg နှင့် မြန်မာ/ထိုင်း စာလုံးမပျက်စေရန် Noto Fonts များ ထည့်သွင်းခြင်း
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    fonts-noto-core \
    fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Python Libraries များ Install လုပ်ခြင်း
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Project ဖိုင်များအားလုံး ကူးထည့်ခြင်း
COPY . .

# Output folder ဖန်တီးခြင်း
RUN mkdir -p /app/outputs && chmod 777 /app/outputs

# Server စတင်ခြင်း (Port 7860 သို့မဟုတ် Render ၏ PORT)
EXPOSE 7860
CMD ["sh", "-c", "uvicorn app:app --host 0.0.0.0 --port ${PORT:-7860}"]
