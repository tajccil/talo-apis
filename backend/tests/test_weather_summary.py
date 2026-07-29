"""Weather read results carry a plain-English ``summary`` (never raw JSON)."""
from app.integrations.google.weather_connector import (
    summarize_current, summarize_forecast, summarize_hourly,
)


def test_current_summary_reads_naturally():
    r = {
        "location": "London", "temperature_c": 18.4, "feels_like_c": 17.0,
        "humidity_percent": 62, "condition": "Partly cloudy", "wind_kph": 12.3,
        "wind_direction": "NW", "precipitation_chance_percent": 20, "uv_index": 4,
    }
    s = summarize_current(r)
    assert s == ("The weather of London is 18°C and partly cloudy "
                 "(feels like 17°C, humidity 62%, wind 12 km/h NW, "
                 "20% chance of rain, UV index 4).")
    # Resolved answers must never append a fake area-clarification loop.
    assert "Which area" not in s


def test_current_summary_handles_missing_fields():
    assert summarize_current({}) == "Here's the current weather for that location."
    assert summarize_current({"location": "Paris", "temperature_c": 9}) == (
        "The weather of Paris is 9°C."
    )


def test_current_summary_no_which_area_for_coords_or_locality():
    for loc in ("12.9039388,77.6011482", "J.P. Nagar"):
        s = summarize_current({"location": loc, "temperature_c": 28, "condition": "Clear"})
        assert "Which area" not in s
        assert loc in s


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


def test_forecast_summary_tomorrow_scope():
    r = {
        "location": "Bengaluru", "scope": "tomorrow",
        "days": [{"date": "2026-07-30", "temp_max_c": 29, "temp_min_c": 21, "condition": "Rain"}],
    }
    s = summarize_forecast(r)
    assert s.startswith("Tomorrow in Bengaluru:")
    assert "5-day" not in s


def test_hourly_summary_rain_focus():
    r = {
        "location": "J.P. Nagar", "focus": "rain",
        "hours": [
            {"time_label": "3 PM", "precipitation_chance_percent": 10},
            {"time_label": "5 PM", "precipitation_chance_percent": 55},
            {"time_label": "7 PM", "precipitation_chance_percent": 20},
        ],
    }
    s = summarize_hourly(r)
    assert "Rain possible" in s
    assert "55%" in s
    assert "5 PM" in s
    assert "5-day" not in s


def test_hourly_summary_no_rain():
    r = {
        "location": "Bengaluru", "focus": "rain",
        "hours": [{"time_label": "4 PM", "precipitation_chance_percent": 5}],
    }
    assert "No meaningful rain" in summarize_hourly(r)
