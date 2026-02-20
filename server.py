import os
import json
import threading
import time
import re
import requests
from bs4 import BeautifulSoup
import pdfplumber
from urllib.parse import urljoin
from datetime import datetime, timedelta
from flask import Flask, jsonify
from flask_cors import CORS

app = Flask(__name__)
CORS(app)  # разрешаем запросы с любых доменов

# Настройки
BASE_URL = "https://mgsu.ru/student/Raspisanie_zanyatii_i_ekzamenov/fayly-raspisaniya-dlya-skachivaniya/"
DATA_DIR = "data"
SCHEDULE_PDF = os.path.join(DATA_DIR, "schedule_mgsu.pdf")
CACHE_FILE = os.path.join(DATA_DIR, "schedule.json")
UPDATE_INTERVAL = 3600  # 1 час

schedule_data = {}
last_update = None
update_lock = threading.Lock()

def ensure_data_dir():
    if not os.path.exists(DATA_DIR):
        os.makedirs(DATA_DIR)

def load_cache():
    global schedule_data, last_update
    if os.path.exists(CACHE_FILE):
        with open(CACHE_FILE, 'r', encoding='utf-8') as f:
            schedule_data = json.load(f)
        last_update = datetime.fromtimestamp(os.path.getmtime(CACHE_FILE))
        print(f"Загружен кэш от {last_update}")

def save_cache():
    with open(CACHE_FILE, 'w', encoding='utf-8') as f:
        json.dump(schedule_data, f, ensure_ascii=False, indent=2)

def get_latest_pdf_url():
    headers = {'User-Agent': 'Mozilla/5.0'}
    resp = requests.get(BASE_URL, headers=headers, timeout=10)
    soup = BeautifulSoup(resp.text, 'html.parser')
    for link in soup.find_all('a', href=True):
        href = link['href'].lower()
        if 'ipgs' in href and '1k' in href and href.endswith('.pdf'):
            return urljoin(BASE_URL, link['href'])
    return None

def download_pdf(url):
    headers = {'User-Agent': 'Mozilla/5.0'}
    resp = requests.get(url, headers=headers, timeout=30)
    resp.raise_for_status()
    with open(SCHEDULE_PDF, 'wb') as f:
        f.write(resp.content)
    return os.path.getsize(SCHEDULE_PDF) > 1000

def parse_pdf():
    data = {}
    with pdfplumber.open(SCHEDULE_PDF) as pdf:
        for page in pdf.pages:
            table = page.extract_table()
            if not table:
                continue

            # Поиск строки с группами
            header_row = None
            header_idx = None
            for i, row in enumerate(table[:10]):
                if row and any(cell and ('ИПГС' in str(cell) or re.search(r'\bПГС\b', str(cell))) for cell in row):
                    header_row = row
                    header_idx = i
                    break
            if not header_row:
                continue

            # Соответствие колонок группам
            group_map = {}
            for col, cell in enumerate(header_row):
                if col >= 2 and cell:
                    text = str(cell).replace('\n', ' ').strip()
                    if len(text) > 2 and re.search(r'[А-Яа-я]', text):
                        clean = re.sub(r'\s+', ' ', text)
                        group_map[col] = clean
                        if clean not in data:
                            data[clean] = {"Even": [], "Odd": []}

            current_day = ""
            rows = table[header_idx+1:] if header_idx else table[1:]
            r = 0
            while r < len(rows):
                row = rows[r]
                if not row or len(row) < 2:
                    r += 1
                    continue

                # День недели
                if row[0] and str(row[0]).strip():
                    day_candidate = str(row[0]).strip()
                    if any(d in day_candidate.lower() for d in ['понедельник','вторник','среда','четверг','пятница','суббота']):
                        current_day = day_candidate
                        r += 1
                        continue

                time_val = str(row[1]).strip() if row[1] else ""
                if not time_val or time_val == '---':
                    r += 1
                    continue

                # Проверка, разбита ли пара на две строки (чётная/нечётная)
                is_split = False
                if r + 1 < len(rows):
                    next_row = rows[r + 1]
                    if next_row and (not next_row[1] or str(next_row[1]).strip() == ''):
                        is_split = True

                for col, group in group_map.items():
                    if col < len(row):
                        top = str(row[col]).strip() if row[col] else ""
                        if top and top != '---':
                            if is_split:
                                data[group]["Odd"].append({"day": current_day, "time": time_val, "subject": top})
                            else:
                                data[group]["Odd"].append({"day": current_day, "time": time_val, "subject": top})
                                data[group]["Even"].append({"day": current_day, "time": time_val, "subject": top})

                        if is_split and r + 1 < len(rows):
                            nrow = rows[r + 1]
                            if col < len(nrow):
                                bottom = str(nrow[col]).strip() if nrow[col] else ""
                                if bottom and bottom != '---':
                                    data[group]["Even"].append({"day": current_day, "time": time_val, "subject": bottom})

                r += 2 if is_split else 1
    return data

def update_data(force=False):
    global schedule_data, last_update
    with update_lock:
        if not force and last_update and (datetime.now() - last_update) < timedelta(seconds=UPDATE_INTERVAL):
            return False
        print("Обновление данных...")
        pdf_url = get_latest_pdf_url()
        if not pdf_url or not download_pdf(pdf_url):
            return False
        try:
            new_data = parse_pdf()
            if new_data:
                schedule_data = new_data
                save_cache()
                last_update = datetime.now()
                return True
        except Exception as e:
            print(f"Ошибка обновления: {e}")
        return False

def background_updater():
    while True:
        time.sleep(UPDATE_INTERVAL)
        update_data()

@app.route('/api/groups', methods=['GET'])
def groups():
    return jsonify({"groups": sorted(schedule_data.keys())})

@app.route('/api/schedule/<group>', methods=['GET'])
def schedule(group):
    if group not in schedule_data:
        return jsonify({"error": "Group not found"}), 404
    return jsonify(schedule_data[group])

@app.route('/api/refresh', methods=['POST'])
def refresh():
    threading.Thread(target=update_data, args=(True,), daemon=True).start()
    return jsonify({"status": "update started"})

if __name__ == '__main__':
    ensure_data_dir()
    load_cache()
    # При старте проверим свежесть кэша
    if not last_update or (datetime.now() - last_update) > timedelta(seconds=UPDATE_INTERVAL):
        update_data()
    # Фоновый поток для периодического обновления
    threading.Thread(target=background_updater, daemon=True).start()
    app.run(host='0.0.0.0', port=5000)