"""Weather read results carry a plain-English ``summary`` (never raw JSON)."""
from app.integrations.google.weather_connector import summarize_current, summarize_forecast


def test_current_summary_reads_naturally():
    r = {
        "location": "London", "temperature_c": 18.4, "feels_like_c": 17.0,
        "humidity_percent": 62, "condition": "Partly cloudy", "wind_kph": 12.3,
        "wind_direction": "NW", "precipitation_chance_percent": 20, "uv_index": 4,
    }
    s = summarize_current(r)
    assert s == ("It's 18°C and partly cloudy in London "
                 "(feels like 17°C, humidity 62%, wind 12 km/h NW, "
                 "20% chance of rain, UV index 4).")


def test_current_summary_handles_missing_fields():
    assert summarize_current({"location": "Paris"}) == "Here's the current weather for Paris."
    assert summarize_current({"location": "Paris", "temperature_c": 9}) == "It's 9°C in Paris."


def test_forecast_summary_lists_days():
    r = {
        "location": "Bengaluru",
        "days": [
            {"date": "2026-07-09", "temp_max_c": 28, "temp_min_c": 20, "condition": "Rain"},
            {"date": "2026-07-10", "temp_max_c": 30, "temp_min_c": 21, "condition": "Sunny"},
        ],
        "count": 2,
    }
    s = summarize_forecast(r)
    assert s == ("2-day forecast for Bengaluru: 2026-07-09: 20°C–28°C, rain; "
                 "2026-07-10: 21°C–30°C, sunny.")


def test_forecast_summary_when_empty():
    assert summarize_forecast({"location": "Nowhere", "days": []}) == \
        "I couldn't find a forecast for Nowhere."
