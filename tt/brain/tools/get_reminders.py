"""Example data only. Keep this function unregistered until it has a provider."""


def get_reminders():
    return {
        "reminders": [
            {"title": "Pick up dry cleaning", "due": "today 6pm"},
            {"title": "Order groceries", "due": "today 8pm"},
        ]
    }
