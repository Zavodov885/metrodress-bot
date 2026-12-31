import requests
from telegram import Update, ReplyKeyboardMarkup, KeyboardButton
from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, filters, ContextTypes
import logging
import os
import re
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

def get_openweather_api_key() -> str:
    api_key = os.getenv("OPENWEATHER_API_KEY")
    if api_key:
        return api_key.strip()

    key_path = os.path.join(os.path.dirname(__file__), "openweather_key.txt")
    if os.path.exists(key_path):
        with open(key_path, "r", encoding="utf-8") as f:
            api_key = f.read().strip()
            if api_key:
                return api_key

    raise RuntimeError(
        "Не задан ключ OpenWeatherMap. "
        "Либо задайте переменную окружения OPENWEATHER_API_KEY, "
        "либо создайте файл openweather_key.txt рядом с main.py и вставьте ключ туда."
    )

DEFAULT_UNITS = 'metric'
DEFAULT_CITY = "Москва"
NOMINATIM_USER_AGENT = "MetroDressWeatherBot/1.0 (contact: none)"

logging.basicConfig(format='%(asctime)s - %(name)s - %(levelname)s - %(message)s', level=logging.INFO)
logger = logging.getLogger(__name__)
# httpx пишет в лог адрес запроса вместе с токеном бота
logging.getLogger("httpx").setLevel(logging.WARNING)

COORDS_RE = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)\s*[, ]\s*([+-]?\d+(?:\.\d+)?)\s*$")
CITY_DISTRICT_RE = re.compile(r"^\s*([^,]{2,}?)\s*,\s*([^,]{2,}?)\s*$")

BTN_WEATHER = {"🌤 Погода", "Узнать погоду", "Получить погоду"}
BTN_REFRESH = {"🔄 Обновить", "Обновить погоду"}
BTN_SEND_LOCATION = {"📍 Гео", "Отправить местоположение"}
BTN_LAST_LOCATION = {"🧭 Прошлая гео", "Использовать прошлое местоположение"}
BTN_CITY = {"🏙 Город", "Сменить город"}
BTN_UNITS = {"🌡 Единицы", "Сменить единицы измерения"}
BTN_5_DAYS = {"📅 5 дней", "Прогноз на 5 дней"}
BTN_TODAY = {"⏰ Сегодня", "Прогноз на текущий день", "Сегодня"}

DEFAULT_HTTP_TIMEOUT_S = 10

_http_session: requests.Session | None = None

def get_http_session() -> requests.Session:
    """
    Shared session with retries/timeouts to reduce flakiness under load.
    """
    global _http_session
    if _http_session is not None:
        return _http_session

    session = requests.Session()
    retries = Retry(
        total=3,
        connect=3,
        read=3,
        status=3,
        backoff_factor=0.5,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET",),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retries, pool_connections=20, pool_maxsize=20)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    _http_session = session
    return session

def format_place(settings: dict) -> str:
    city = (settings.get("city") or "").strip()
    district = (settings.get("district") or "").strip()
    if city and district:
        return f"\"{city}\", \"{district}\""
    if city:
        return f"\"{city}\""
    if district:
        return f"\"{district}\""
    return "\"вашем местоположении\""

def build_weather_text(data: dict, units: str, place_label: str) -> str:
    temperature = data['main']['temp']
    weather_description = data['weather'][0]['description']
    wind_speed = data['wind']['speed']
    feels_like = data['main'].get('feels_like')
    humidity = data['main'].get('humidity')
    recommendations = get_clothing_recommendations_with_jokes(weather_description, temperature)
    unit_symbol = "C" if units == "metric" else "F"
    feels_like_text = (
        f"\n🤍 Ощущается как: {feels_like:.1f}°{unit_symbol}"
        if isinstance(feels_like, (int, float))
        else ""
    )
    humidity_text = (
        f"\n💧 Влажность: {humidity}%"
        if isinstance(humidity, (int, float))
        else ""
    )
    return (
        f'🌍 Погода сейчас: {place_label}\n'
        f'━━━━━━━━━━━━━━━━━━\n'
        f'🌡 Температура: {temperature:.1f}°{unit_symbol}{feels_like_text}\n'
        f'☁️ На улице: {weather_description}\n'
        f'💨 Ветер: {wind_speed:.1f} м/с{humidity_text}\n'
        f'━━━━━━━━━━━━━━━━━━\n'
        f'👗 Что надеть:\n{recommendations}\n\n'
        f'🏙 Хотите другой город? Нажмите кнопку «🏙 Город».'
    )

def get_current_weather_payload_and_place(settings: dict, units: str, api_key: str) -> tuple[dict | None, str, str | None]:
    """
    Returns: (payload_if_ok, place_label, error_text_if_any)
    """
    place_label = format_place(settings)
    if settings.get("lat") is not None and settings.get("lon") is not None:
        lat = settings["lat"]
        lon = settings["lon"]
        url = f'https://api.openweathermap.org/data/2.5/weather?lat={lat}&lon={lon}&appid={api_key}&units={units}&lang=ru'
    else:
        city = settings.get("city") or DEFAULT_CITY
        url = f'https://api.openweathermap.org/data/2.5/weather?q={city}&appid={api_key}&units={units}&lang=ru'

    try:
        response = get_http_session().get(url, timeout=DEFAULT_HTTP_TIMEOUT_S)
        if response.status_code == 200:
            return response.json(), place_label, None
    except Exception as e:
        logger.exception("OpenWeather request failed: %s", e)
        return None, place_label, "Сервис погоды временно недоступен. Попробуйте ещё раз через минуту."

    try:
        payload = response.json()
        message = payload.get("message") if isinstance(payload, dict) else None
    except Exception:
        message = None
    details = f" (HTTP {response.status_code})" + (f": {message}" if message else "")
    return None, place_label, (
        "Не удалось получить данные о погоде. "
        "Проверьте ключ OpenWeatherMap (OPENWEATHER_API_KEY или openweather_key.txt)"
        f"{details}"
    )

def get_user_settings(context: ContextTypes.DEFAULT_TYPE) -> dict:
    """
    Per-user storage (no globals): context.user_data is separate for each Telegram user.
    """
    if "units" not in context.user_data:
        context.user_data["units"] = DEFAULT_UNITS
    if "city" not in context.user_data:
        context.user_data["city"] = DEFAULT_CITY
    return context.user_data

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    keyboard = [
        [KeyboardButton("🌤 Погода"), KeyboardButton("🔄 Обновить")],
        [KeyboardButton("📍 Гео", request_location=True), KeyboardButton("🧭 Прошлая гео")],
        [KeyboardButton("🏙 Город"), KeyboardButton("🌡 Единицы")],
        [KeyboardButton("📅 5 дней"), KeyboardButton("⏰ Сегодня")]
    ]
    reply_markup = ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
    await update.message.reply_text(
        "Привет! Я бот для получения погоды. Выберите действие.\n\n"
        "Если кнопка «Отправить местоположение» не работает (часто на ПК), "
        "можно отправить координаты текстом, например: 55.7522, 37.6156",
        reply_markup=reply_markup
    )

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    settings = get_user_settings(context)
    text = update.message.text

    if text in BTN_LAST_LOCATION:
        if settings.get("last_lat") is None or settings.get("last_lon") is None:
            await update.message.reply_text("Прошлое местоположение не найдено. Сначала отправьте местоположение или координаты.")
            return

        settings["lat"] = settings["last_lat"]
        settings["lon"] = settings["last_lon"]
        if settings.get("last_city"):
            settings["city"] = settings["last_city"]
        if settings.get("last_district"):
            settings["district"] = settings["last_district"]
        else:
            settings.pop("district", None)

        await get_weather(update, context, lead_text=f"Ок, использую прошлое местоположение: {format_place(settings)}")
        return

    if text in BTN_WEATHER or text in BTN_REFRESH:
        await get_weather(update, context)
        return

    if text in BTN_CITY:
        settings["awaiting_city_input"] = True
        await update.message.reply_text('Введите название города (или "Город, Район"):')
        return

    if text in BTN_UNITS:
        settings["units"] = 'imperial' if settings["units"] == 'metric' else 'metric'
        unit_label = 'Фаренгейт' if settings["units"] == 'imperial' else 'Цельсий'
        await get_weather(update, context, lead_text=f'Единицы измерения изменены на {unit_label}.')
        return

    if text in BTN_5_DAYS:
        await get_5_day_forecast(update, context)
        return

    if text in BTN_TODAY:
        await get_hourly_forecast(update, context)
        return

    # Координаты текстом: "lat, lon" или "lat lon"
    if isinstance(text, str):
        m = COORDS_RE.match(text)
        if m:
            try:
                lat = float(m.group(1))
                lon = float(m.group(2))
                if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                    raise ValueError("out of range")
            except Exception:
                await update.message.reply_text("Координаты не распознаны. Пример: 55.7522, 37.6156")
                return

            settings["lat"] = lat
            settings["lon"] = lon
            settings["last_lat"] = lat
            settings["last_lon"] = lon

            address = reverse_geocode_osm(lat, lon)
            city, district, precise = extract_city_and_district(address)
            if city:
                settings["city"] = city
                settings["last_city"] = city
            if district:
                settings["district"] = district
                settings["last_district"] = district
            else:
                settings.pop("district", None)
                settings.pop("last_district", None)

            lines = [f"📍 Координаты получены: {lat:.5f}, {lon:.5f}"]
            if precise:
                lines.append(f"🧭 Точка: {precise}")
            if city:
                lines.append(f"🏙 Город: {city}")
            if district:
                lines.append(f"🗺 Район: {district}")
            units = settings["units"]
            try:
                api_key = get_openweather_api_key()
            except RuntimeError as e:
                await update.message.reply_text("\n".join(lines + ["", str(e)]))
                return

            payload, place_label, err = get_current_weather_payload_and_place(settings, units, api_key)
            if err:
                await update.message.reply_text("\n".join(lines + ["", err]))
                return

            weather_text = build_weather_text(payload, units, place_label)
            await update.message.reply_text("\n".join(lines + ["", weather_text]))
            return

    # Если включён режим смены города, воспринимаем следующий текст как город/город+район.
    if settings.get("awaiting_city_input"):
        raw = text.strip() if isinstance(text, str) else text
        settings["awaiting_city_input"] = False
        if isinstance(raw, str) and raw:
            md = CITY_DISTRICT_RE.match(raw)
            if md:
                city = md.group(1).strip()
                district = md.group(2).strip()
                settings["city"] = city
                settings["district"] = district
            else:
                settings["city"] = raw
                settings.pop("district", None)

            # Переключаемся в режим "по городу", при этом last_* геополя сохраняются.
            settings.pop("lat", None)
            settings.pop("lon", None)

            await get_weather(update, context, lead_text=f"Ок, сохранил локацию: {format_place(settings)}")
            return

    # Иной текст не обрабатываем как команду, чтобы не было лишних сообщений.
    await update.message.reply_text("Используйте кнопки ниже или выберите «🏙 Город», чтобы изменить город.")
    return


async def get_weather(update: Update, context: ContextTypes.DEFAULT_TYPE, lead_text: str | None = None):
    settings = get_user_settings(context)
    units = settings["units"]
    try:
        api_key = get_openweather_api_key()
    except RuntimeError as e:
        await update.message.reply_text(str(e))
        return

    payload, place_label, err = get_current_weather_payload_and_place(settings, units, api_key)
    if err:
        await update.message.reply_text(err)
        return

    weather_text = build_weather_text(payload, units, place_label)
    final_text = f"{lead_text}\n\n{weather_text}" if lead_text else weather_text
    await update.message.reply_text(final_text)



async def get_5_day_forecast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    settings = get_user_settings(context)
    units = settings["units"]
    try:
        api_key = get_openweather_api_key()
    except RuntimeError as e:
        await update.message.reply_text(str(e))
        return


    if settings.get("lat") is not None and settings.get("lon") is not None:
        lat = settings["lat"]
        lon = settings["lon"]
        url = f'https://api.openweathermap.org/data/2.5/forecast?lat={lat}&lon={lon}&appid={api_key}&units={units}&lang=ru'
        place_label = format_place(settings)
    else:
        city = settings.get("city") or DEFAULT_CITY
        url = f'https://api.openweathermap.org/data/2.5/forecast?q={city}&appid={api_key}&units={units}&lang=ru'
        place_label = format_place(settings)
    try:
        response = get_http_session().get(url, timeout=DEFAULT_HTTP_TIMEOUT_S)
    except Exception as e:
        logger.exception("OpenWeather forecast request failed: %s", e)
        await update.message.reply_text("Сервис прогноза временно недоступен. Попробуйте ещё раз чуть позже.")
        return

    if response.status_code == 200:
        data = response.json()
        # Группировка прогноза по дням с суммой осадков за сутки.
        by_day = {}
        for item in data.get("list", []):
            dt_txt = item.get("dt_txt", "")
            if " " not in dt_txt:
                continue
            date_part, time_part = dt_txt.split(" ")
            bucket = by_day.setdefault(date_part, {"day": None, "night": None, "rain": 0.0, "snow": 0.0, "first": item})

            hour = int(time_part[:2])
            if hour in (12, 15):
                bucket["day"] = item
            if hour in (0, 3, 21):
                bucket["night"] = item

            bucket["rain"] += float(item.get("rain", {}).get("3h", 0.0) or 0.0)
            bucket["snow"] += float(item.get("snow", {}).get("3h", 0.0) or 0.0)

            if bucket["day"] is None and 9 <= hour <= 18:
                bucket["day"] = item
            if bucket["night"] is None and (hour <= 6 or hour >= 21):
                bucket["night"] = item

        unit_suffix = "C" if units == "metric" else "F"
        forecast_message = f"📅 Прогноз на 5 дней: {place_label}\n"
        for date_part, bucket in list(by_day.items())[:5]:
            day_item = bucket["day"] or bucket["first"]
            night_item = bucket["night"] or bucket["first"]
            day_temp = day_item["main"]["temp"]
            night_temp = night_item["main"]["temp"]
            day_desc = day_item["weather"][0]["description"]
            night_desc = night_item["weather"][0]["description"]
            total_precip = bucket["rain"] + bucket["snow"]
            forecast_message += (
                f"\n📆 {date_part}\n"
                f"🌞 День: {day_temp:.1f}°{unit_suffix}, {day_desc}\n"
                f"🌙 Ночь: {night_temp:.1f}°{unit_suffix}, {night_desc}\n"
                f"💧 Осадки за день: {total_precip:.1f} мм\n"
            )

        await update.message.reply_text(forecast_message)
    else:
        try:
            payload = response.json()
            message = payload.get("message") if isinstance(payload, dict) else None
        except Exception:
            message = None

        details = f" (HTTP {response.status_code})" + (f": {message}" if message else "")
        await update.message.reply_text(
            "Не удалось получить данные о прогнозе. "
            "Проверьте ключ OpenWeatherMap (OPENWEATHER_API_KEY или openweather_key.txt)"
            f"{details}"
        )

async def get_hourly_forecast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    settings = get_user_settings(context)
    units = settings["units"]
    try:
        api_key = get_openweather_api_key()
    except RuntimeError as e:
        await update.message.reply_text(str(e))
        return

    if settings.get("lat") is not None and settings.get("lon") is not None:
        lat = settings["lat"]
        lon = settings["lon"]
        url = f'https://api.openweathermap.org/data/2.5/forecast?lat={lat}&lon={lon}&appid={api_key}&units={units}&lang=ru'
        place_label = format_place(settings)
    else:
        city = settings.get("city") or DEFAULT_CITY
        url = f'https://api.openweathermap.org/data/2.5/forecast?q={city}&appid={api_key}&units={units}&lang=ru'
        place_label = format_place(settings)
    try:
        response = get_http_session().get(url, timeout=DEFAULT_HTTP_TIMEOUT_S)
    except Exception as e:
        logger.exception("OpenWeather hourly forecast request failed: %s", e)
        await update.message.reply_text("Сервис прогноза временно недоступен. Попробуйте ещё раз чуть позже.")
        return

    if response.status_code == 200:
        data = response.json()
        hourly_message = f"⏰ Прогноз на сегодня: {place_label}\n"
        unit_suffix = "C" if units == "metric" else "F"
        today = None
        for item in data.get("list", []):
            dt_txt = item.get("dt_txt", "")
            if " " not in dt_txt:
                continue
            date_part, time_part = dt_txt.split(" ")
            if today is None:
                today = date_part
            if date_part != today:
                continue
            temperature = item["main"]["temp"]
            weather_description = item["weather"][0]["description"]
            precipitation = float(item.get("rain", {}).get("3h", 0.0) or 0.0) + float(item.get("snow", {}).get("3h", 0.0) or 0.0)
            hourly_message += (
                f"\n🕒 {time_part[:5]} — {temperature:.1f}°{unit_suffix}, {weather_description}"
                f", осадки: {precipitation:.1f} мм"
            )

        hourly_message += "\n\nℹ️ OpenWeather в бесплатном тарифе даёт шаг прогноза каждые 3 часа."
        await update.message.reply_text(hourly_message)
    else:
        try:
            payload = response.json()
            message = payload.get("message") if isinstance(payload, dict) else None
        except Exception:
            message = None

        details = f" (HTTP {response.status_code})" + (f": {message}" if message else "")
        await update.message.reply_text(
            "Не удалось получить данные о почасовом прогнозе. "
            "Проверьте ключ OpenWeatherMap (OPENWEATHER_API_KEY или openweather_key.txt)"
            f"{details}"
        )


def reverse_geocode_osm(lat: float, lon: float) -> dict | None:
    """
    Reverse geocoding через Nominatim (OpenStreetMap).
    Возвращает address dict (может содержать city_district/suburb/city/etc).
    """
    try:
        url = "https://nominatim.openstreetmap.org/reverse"
        params = {
            "format": "jsonv2",
            "lat": str(lat),
            "lon": str(lon),
            "accept-language": "ru",
            "zoom": "18",
            "addressdetails": "1",
        }
        headers = {"User-Agent": NOMINATIM_USER_AGENT}
        resp = get_http_session().get(url, params=params, headers=headers, timeout=DEFAULT_HTTP_TIMEOUT_S)
        if resp.status_code != 200:
            return None
        data = resp.json()
        return data.get("address")
    except Exception:
        return None


def extract_city_and_district(address: dict | None) -> tuple[str | None, str | None, str | None]:
    if not address:
        return None, None, None

    city = (
        address.get("city")
        or address.get("town")
        or address.get("municipality")
        or address.get("village")
        or address.get("state")
    )

    # В РФ чаще всего: city_district / suburb / borough / neighbourhood
    district = (
        address.get("city_district")
        or address.get("suburb")
        or address.get("borough")
        or address.get("neighbourhood")
        or address.get("county")
    )

    # Более точная строка для пользователя (улица/дом), если есть
    parts = []
    if address.get("road"):
        parts.append(address["road"])
    if address.get("house_number"):
        parts.append(address["house_number"])
    if not parts and address.get("pedestrian"):
        parts.append(address["pedestrian"])
    if not parts and address.get("display_name"):
        parts.append(address["display_name"])
    precise = ", ".join(parts) if parts else None

    return city, district, precise


async def handle_location(update: Update, context: ContextTypes.DEFAULT_TYPE):
    settings = get_user_settings(context)
    loc = update.message.location
    if not loc:
        return

    settings["lat"] = loc.latitude
    settings["lon"] = loc.longitude
    settings["last_lat"] = loc.latitude
    settings["last_lon"] = loc.longitude

    address = reverse_geocode_osm(loc.latitude, loc.longitude)
    city, district, precise = extract_city_and_district(address)

    if city:
        settings["city"] = city
        settings["last_city"] = city
    if district:
        settings["district"] = district
        settings["last_district"] = district
    else:
        settings.pop("district", None)
        settings.pop("last_district", None)

    lines = [f"📍 Местоположение получено: {loc.latitude:.5f}, {loc.longitude:.5f}"]
    if precise:
        lines.append(f"🧭 Точка: {precise}")
    if city:
        lines.append(f"🏙 Город: {city}")
    if district:
        lines.append(f"🗺 Район: {district}")

    units = settings["units"]
    try:
        api_key = get_openweather_api_key()
    except RuntimeError as e:
        await update.message.reply_text("\n".join(lines + ["", str(e)]))
        return

    payload, place_label, err = get_current_weather_payload_and_place(settings, units, api_key)
    if err:
        await update.message.reply_text("\n".join(lines + ["", err]))
        return

    weather_text = build_weather_text(payload, units, place_label)
    await update.message.reply_text("\n".join(lines + ["", weather_text]))


def get_clothing_recommendations_with_jokes(weather_description, temperature=None):
    wd = (weather_description or "").lower().strip()

    # Дополнительные универсальные варианты (рус/англ), чтобы реже срабатывал fallback.
    if ("пасмур" in wd) or ("overcast" in wd):
        return "☁️ Пасмурно. Наденьте худи или легкую куртку, закрытую обувь и при желании возьмите зонт.\n\n🧥 Облачно не значит скучно - слой за слоем и комфорт обеспечен!"
    if ("ясно" in wd) or ("clear sky" in wd) or ("солнечно" in wd):
        return "☀️ Ясно. Отлично подойдут футболка/лонгслив, легкие брюки или джинсы, кепка и очки.\n\n😎 Погода так и зовет на прогулку!"
    if ("дожд" in wd) or ("drizzle" in wd) or ("rain" in wd) or ("морось" in wd):
        return "🌧 Влажно и дождливо. Возьмите зонт, наденьте непромокаемую куртку и обувь с плотной подошвой.\n\n☔ Сухие ноги = отличное настроение."
    if ("снег" in wd) or ("snow" in wd) or ("метель" in wd):
        return "❄️ Снежно. Нужны теплая куртка, шапка, перчатки, шарф и зимняя обувь.\n\n🧣 В такую погоду главное - тепло и многослойность."
    if ("гроза" in wd) or ("thunderstorm" in wd):
        return "⛈ Гроза. Лучше остаться в помещении, а если выходите - непромокаемая верхняя одежда и зонт.\n\n⚡ Безопасность сегодня важнее стиля."
    if ("туман" in wd) or ("мгла" in wd) or ("mist" in wd) or ("fog" in wd) or ("haze" in wd):
        return "🌫 Пониженная видимость. Наденьте заметную верхнюю одежду, закрытую обувь и возьмите легкую куртку.\n\n👀 В туман лучше быть заметнее для всех."
    if 'ясное небо' in weather_description:
        return "☀️ Чистое небо! Идеальный день для прогулки. Легкая одежда, шляпа и солнцезащитные очки вам пригодятся.\n\n🌈 Почему солнце всегда улыбается? Потому что оно знает, что светит всему миру!"
    
    elif 'небольшая облачность' in weather_description:
        return "🌤 Небольшое количество облаков. Прекрасная погода для прогулки. Легкая одежда отлично подойдет.\n\n😌 Почему облака всегда в хорошем расположении духа? Потому что они не слишком перегружены!"
    
    elif 'разрозненные облака' in weather_description:
        return "⛅️ Разрозненные облака. Можно носить легкую одежду, но не забудьте взять с собой куртку на случай прохлады.\n\n🌥 Как облака выбирают свои маршруты? Они всегда идут по ветру!"
    
    elif 'облачность' in weather_description:
        return "☁️ Облачность, но все еще солнечно. Легкая куртка пригодится для прогулки на свежем воздухе.\n\n😄 Почему облака всегда выглядят так весело? Потому что они любят свой 'облачный' бизнес!"
    
    elif 'лёгкий дождь' in weather_description:
        return "🌧 Легкий дождь. Не забудьте зонтик и водонепроницаемую обувь!\n\n💦 Почему дожди так любят вечеринки? Потому что они всегда приносят веселье!"
    
    elif 'небольшой дождь' in weather_description:
        return "🌦 Небольшой дождь. Лучше надеть водонепроницаемую одежду и взять зонт.\n\n💧 Почему дожди всегда приносят вдохновение? Потому что они делают мир свежим!"
    
    elif 'умеренный дождь' in weather_description:
        return "🌧 Умеренный дождь. Одевайтесь в непромокаемые вещи и постарайтесь оставаться сухими!\n\n😅 Почему дожди всегда вызывают улыбки? Потому что они освежают атмосферу!"
    
    elif 'сильный дождь' in weather_description:
        return "🌧 Сильный дождь. Лучше остаться дома. Если выходите, наденьте непромокаемую одежду!\n\n😜 Почему сильный дождь показал 'музыку'? Потому что он всегда в ритме!"
    
    elif 'очень сильный дождь' in weather_description:
        return "🌧 Очень сильный дождь. Не выходите без хорошей непромокаемой одежды и сапог!\n\n☔️ Почему дождь всегда переносит свои подарки? Потому что он щедрый и увлажняющий!"
    
    elif 'легкий снег' in weather_description:
        return "🌨 Легкий снег. Одевайтесь тепло, не забудьте шапку и перчатки!\n\n❄️ Почему снег всегда такой умиротворяющий? Потому что он покрывает землю белым покрывалом!"
    
    elif 'дождь и снег' in weather_description:
        return "🌨 Дождь и снег. Эта погода требует слоями: оставайтесь в тепле и не забудьте зонт!\n\n️🎉 Почему дожди и снег всегда устраивают 'валенки'? Потому что они любят танцевать!"
    
    elif 'слякоть' in weather_description:
        return "🌧 Слякоть. Одевайтесь в защитную одежду, чтобы остаться сухим и теплым!\n\n😜 Почему слякоть всегда звонит в двери? Она хочет, чтобы вы были осторожны!"
    
    elif 'гроза с легким дождем' in weather_description:
        return "⛈ Гроза с легким дождем. Лучше оставаться дома и избегать открытых пространств.\n\n⚡️ Почему грозы всегда хороши в шутках? Потому что они любят громко смеяться!"
    
    elif 'гроза с дождем' in weather_description:
        return "⛈ Гроза с дождем. Будьте осторожны, держитесь подальше от открытых площадок!\n\n⚡️ Почему гром иногда так шумный? Потому что он всегда рад пожаловать на вечеринку!"
    
    elif 'гроза с сильным дождем' in weather_description:

        return "⛈ Гроза с сильным дождем. Лучше оставаться дома и избегать открытых площадок!\n\n😱 Почему гром всегда так похож на мощную музыку? Потому что он захватывает вашу душу!"
    elif 'сильная гроза с дождем' in weather_description:
        return "⛈ Сильная гроза с дождем. На улице опасно, оставайтесь в безопасности!\n\n🌩 Почему грозы всегда такие щедрые? Потому что они любят раздавать 'дождевые подарки'!"
    
    elif 'пелена тумана' in weather_description:
        return "🌫 Пелена тумана. Будьте осторожны на дорогах и выбирайте яркую одежду.\n\n💨 Почему дым всегда играет в прятки? Потому что он всегда исчезает в воздухе!"
    
    elif 'дым' in weather_description:
        return "💨 Дым. Не забудьте защиту для дыхательных путей и постарайтесь оставаться в помещении.\n\n🔥 Почему дым всегда такой загадочный? Потому что он всегда уходит в небытие!"
    
    elif 'пыль' in weather_description:
        return "🌪 Пыль. Возьмите маску и защищайте дыхательные пути, когда выходите.\n\n😷 Почему пыль всегда оставляет следы? Потому что она никогда не может оставить историю!"
    
    elif 'песок' in weather_description:
        return "🏜 Песок. Ветрено и пыльно. Одевайтесь в защитные очки и маску!\n\n🏖 Почему песок всегда так веселится? Потому что он знаком со всеми 'пляжными' шутками!"
    
    elif 'пепел' in weather_description:
        return "🌋 Пепел. Лучше оставаться в помещении и избегать дыхания пеплом.\n\n🕊 Почему пепел никогда не потеряется? Потому что он всегда на высоте!"
    
    elif 'штормовой ветер' in weather_description:
        return "🌪 Штормовой ветер. Будьте осторожны и оставайтесь под крышей, пока не утихнет.\n\n🌬 Почему шквал всегда шагает вперед? Он хочет быть в курсе событий!"
    
    elif 'торнадо' in weather_description:
        return "🌪 Торнадо. Очень опасно! Сохраняйте спокойствие и ищите укрытие.\n\n🚨 Почему торнадо всегда в центре внимания? Потому что он всегда устраивает волнение!"
    
    elif 'экстремальный ветер' in weather_description:
        return "💨 Экстремальный ветер. Будьте осторожны, старайтесь не выходить на улицу!\n\n🌪 Почему сильный ветер всегда поднимает настроение? Потому что он заставляет нас ощущать жизнь!"
    
    elif 'ясно' in weather_description:
        return "☀️ Ясно! Идеальный день для прогулки. Легкая одежда, шляпа и солнцезащитные очки Вам пригодятся.\n\n🌈 Почему солнце всегда улыбается? Потому что оно знает, что светит всему миру!"
    
    elif 'пасмурно' in weather_description:
        return "☁️ Пасмурно. Лучше надеть легкую куртку или худи.\n\n🫖 Хороший повод взять с собой теплый чай!"

    elif 'облачно' in weather_description:
        return "☁️ Облачно. Легкая куртка пригодится для прогулки на свежем воздухе.\n\n😄 Почему облака всегда выглядят так весело? Потому что они любят свой 'облачный' бизнес!"

    elif 'переменная облачность' in weather_description:
        return "⛅️ Переменная облачность. Можно носить легкую одежду, но не забудьте взять с собой куртку на случай прохлады.\n\n🌥 Как облака выбирают свои маршруты? Они всегда идут по ветру!"

    elif 'дождь' in weather_description:
        return "🌧 Дождь. Не забудьте зонтик и водонепроницаемую обувь!\n\n💦 Почему дожди так любят вечеринки? Потому что они всегда приносят веселье!"

    elif 'ливень' in weather_description:
        return "🌧 Ливень. Подготовьтесь к сильному дождю. Зонтик и непромокаемая одежда обязательны!\n\n💧 Почему ливень всегда приходит в гости? Потому что он любит делать 'мокрые' сюрпризы!"

    elif 'мелкий дождь' in weather_description:
        return "🌦 Мелкий дождь. Легкий дождевик будет кстати.\n\n☔️ Почему мелкий дождь всегда такой тихий? Потому что он не хочет никого разбудить!"

    elif 'морось' in weather_description:
        return "🌧 Морось. Легкий дождевик будет полезен.\n\n🌧 Почему морось всегда такая загадочная? Потому что она приходит и уходит, не оставляя следов!"

    elif 'снег' in weather_description:
        return "❄️ Снег. Убедитесь, что у Вас есть теплые вещи и обувь!\n\n⛄️ Почему снег всегда такой веселый? Потому что он любит играть в снежки!"

    elif 'снегопад' in weather_description:
        return "❄️ Снегопад. Время для теплой одежды и зимних ботинок!\n\n🌨 Почему снегопад всегда приносит радость? Потому что он создает зимнюю сказку!"

    elif 'пуховый снег' in weather_description:
        return "❄️ Пуховый снег. Отличное время для катания на санках!\n\n🎿 Почему пуховый снег такой мягкий? Потому что он обнимает землю!"

    elif 'ледяной дождь' in weather_description:
        return "🌨 Ледяной дождь. Будьте осторожны на улице, лучше оставаться дома!\n\n❄️ Почему ледяной дождь всегда такой скользкий? Потому что он любит играть в прятки!"

    elif 'град' in weather_description:
        return "🌨 Град. Не забудьте укрыться!\n\n🌩 Почему град всегда такой неожиданный? Потому что он приходит, когда Вы меньше всего этого ожидаете!"
    
    elif 'гром' in weather_description:
            return "⚡️ Гром и молния! Берегитесь, не выходите на улицу без необходимости.\n\n🌩 Почему гром всегда такой громкий? Потому что он хочет, чтобы его 'услышали'!"
    
    elif 'туман' in weather_description:
        return "🌫 Туман. Осторожно на дорогах, видимость плохая.\n\n🌁 Почему туман всегда такой таинственный? Потому что он скрывает все секреты!"

    elif 'мгла' in weather_description:
        return "🌫 Мгла. Будьте осторожны, видимость ограничена.\n\n🌫 Почему мгла всегда такая загадочная? Потому что она прячет все на своем пути!"

    elif 'ветер' in weather_description:
        return "💨 Ветер. Легкая одежда подойдет, но не забудьте о ветровке!\n\n🍃 Почему ветер всегда такой веселый? Потому что он любит играть с листьями!"

    elif 'легкий ветер' in weather_description:
        return "🍃 Легкий ветер. Отличное время для прогулки на свежем воздухе.\n\n🌬 Почему легкий ветер всегда такой дружелюбный? Потому что он любит общаться!"

    elif 'умеренный ветер' in weather_description:
        return "🌬 Умеренный ветер. Легкая куртка пригодится.\n\n💨 Почему умеренный ветер всегда такой уравновешенный? Потому что он знает, как поддерживать баланс!"

    elif 'сильный ветер' in weather_description:
        return "💨 Сильный ветер. Убедитесь, что Вы одеты по погоде!\n\n🌪 Почему сильный ветер всегда такой мощный? Потому что он не боится ничего!"

    elif 'штормовой ветер' in weather_description:
        return "🌪 Штормовой ветер. Лучше оставаться дома и не выходить на улицу!\n\n🌊 Почему штормовой ветер всегда такой громкий? Потому что он любит делать шум!"

    elif 'ураган' in weather_description:
        return "🌪 Ураган. Очень опасно, оставайтесь в безопасности!\n\n🌪 Почему ураган всегда такой разрушительный? Потому что он приходит с сильным намерением!"

    elif 'гром и молния' in weather_description:
        return "⚡️ Гром и молния. Лучше оставаться в помещении!\n\n🌩 Почему гром всегда такой громкий? Потому что он хочет быть услышанным!"

    elif 'грозы' in weather_description:
        return "⛈ Грозы. Найдите укрытие и оставайтесь в безопасности!\n\n⛈ Почему грозы всегда такие драматичные? Потому что они любят делать шоу!"

    elif 'сухо' in weather_description:
        return "🌞 Сухо. Отличное время для прогулки на свежем воздухе!\n\n🌵 Почему сухо всегда так приятно? Потому что это идеальное время для отдыха!"

    elif 'жарко' in weather_description:
        return "🌞 Жарко. Не забудьте пить много воды и носить легкую одежду!\n\n🌞 Почему жарко всегда так весело? Потому что это время для пляжа!"

    elif 'холодно' in weather_description:
        return "❄️ Холодно. Убедитесь, что Вы тепло одеты!\n\n🧣 Почему холодно всегда так зимне? Потому что это время для горячего шоколада!"

    elif 'влажно' in weather_description:
        return "💧 Влажно. Легкая одежда и зонт будут полезны!\n\n🌧 Почему влажно всегда так освежает? Потому что это время для дождя!"

    elif 'заморозки' in weather_description:
        return "❄️ Заморозки. Убедитесь, что Вы одеты тепло!\n\n❄️ Почему заморозки всегда такие холодные? Потому что они любят морозное утро!"

    elif 'пыльная буря' in weather_description:
        return "🌪 Пыльная буря. Лучше оставаться в помещении!\n\n🌪 Почему пыльная буря всегда такая беспокойная? Потому что она любит создавать хаос!"

    elif 'солнечно' in weather_description:
        return "☀️ Солнечно! Идеальный день для прогулки на улице.\n\n🌞 Почему солнце всегда такое яркое? Потому что оно знает, как делать день лучше!"

    elif 'метель' in weather_description:
        return "❄️ Метель. Осторожно на дорогах, лучше оставаться дома!\n\n🌨 Почему метель всегда такая волшебная? Потому что она создает зимнюю сказку!"

    elif 'дымка' in weather_description:
        return "🌫 Дымка. Будьте осторожны на дороге!\n\n🌫 Почему дымка всегда такая загадочная? Потому что она скрывает все на своем пути!"

    elif 'обледенение' in weather_description:
        return "❄️ Обледенение. Будьте осторожны на улице!\n\n❄️ Почему обледенение всегда такое опасное? Потому что оно делает дороги скользкими!"

    elif 'снежная буря' in weather_description:
        return "❄️ Снежная буря. Оставайтесь в безопасности дома!\n\n🌨 Почему снежная буря всегда такая сильная? Потому что она приносит много снега!"

    elif 'песчаная буря' in weather_description:
        return "🌪 Песчаная буря. Лучше оставаться в помещении!\n\n🌪 Почему песчаная буря всегда такая беспокойная? Потому что она любит создавать хаос!"

    elif 'непогода' in weather_description:
        return "🌧 Непогода. Лучше остаться дома и не выходить без необходимости!\n\n🌩 Почему непогода всегда такая капризная? Потому что она любит делать сюрпризы!"
    elif 'шторм' in weather_description:
        return "🌩 Шторм! Лучше оставаться в помещении и не выходить на улицу.\n\n⚡️ Почему шторм всегда такой мощный? Потому что он любит 'дуть' на полную катушку!"
    

    
    # Умный fallback по температуре, если описание редкое/нестандартное.
    if isinstance(temperature, (int, float)):
        if temperature <= -10:
            return "🥶 Очень холодно. Пуховик, термобелье, свитер, шапка, шарф, перчатки и зимние ботинки обязательны."
        if temperature <= 0:
            return "❄️ Морозно. Теплая куртка, шапка, перчатки, шарф и утепленная обувь будут в самый раз."
        if temperature <= 8:
            return "🧥 Прохладно. Наденьте куртку/пальто, свитер или худи, плотные брюки и закрытую обувь."
        if temperature <= 15:
            return "🌥 Свежо. Подойдут ветровка или легкая куртка, лонгслив/свитер и кроссовки."
        if temperature <= 23:
            return "🙂 Комфортно. Футболка или рубашка, джинсы/брюки, легкая обувь."
        if temperature <= 30:
            return "🌞 Тепло. Легкая одежда из дышащих тканей, кепка и вода с собой."
        return "🔥 Очень жарко. Самая легкая одежда, головной убор, вода и по возможности тень."

    return "🌤 Погода нестандартная. Ориентируйтесь на температуру, ветер и осадки: лучше одеться слоями."




def build_application(bot_token: str):
    application = ApplicationBuilder().token(bot_token).build()

    application.add_handler(CommandHandler("start", start))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    application.add_handler(MessageHandler(filters.LOCATION, handle_location))
    return application


def main():
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not bot_token:
        token_path = os.path.join(os.path.dirname(__file__), "bot_token.txt")
        if os.path.exists(token_path):
            with open(token_path, "r", encoding="utf-8") as f:
                bot_token = f.read().strip()

    if not bot_token:
        raise RuntimeError(
            "Не задан токен бота. "
            "Либо задайте переменную окружения TELEGRAM_BOT_TOKEN, "
            "либо создайте файл bot_token.txt рядом с main.py и вставьте токен туда."
        )

    application = build_application(bot_token)
    application.run_polling(drop_pending_updates=True, allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
