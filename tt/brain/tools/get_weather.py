"""Example data only. Keep this function unregistered until it has a provider."""


def get_weather(city: str):
    return {
        "city": city,
        "summary": "Sunny",
        "temp_c": 22,
        "temp_f": 72,
    }
