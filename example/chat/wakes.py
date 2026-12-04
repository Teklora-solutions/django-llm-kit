"""Wakes for the demo: the agents start work on their own (see the "Waking agents" guide).

* ``notes.related``: when someone writes a note, the researcher looks for their notes on the same
  subject, acting as that user, so it sees only their notes.
* ``notes.daily``: every day, each user with notes gets a summary in their own standing thread
  (one run per user, ``for_each``), capped at $1 a day across them all.

The daily one needs the ticker: ``python manage.py llm_kit_wake --loop 60`` in a second terminal.
Watch both in the admin: *LLM Kit → Wake states* (fire now, pause, override the schedule) and
*Wake logs* (what each event started, or why it didn't).
"""

from django.contrib.auth import get_user_model

from chat.models import Note
from llm_kit import wakes
from llm_kit.wakes import every, on_save

wakes.wake(
    "notes.related",
    agent="chat.researcher",
    when=on_save(Note, created=True, data=lambda note: {"pk": note.pk, "owner": note.owner_id}),
    task="Find my other notes on the same subject as note {data[pk]}, and list their ids.",
    act_as=lambda event: get_user_model().objects.get(pk=event.data["owner"]),
    thread="new",
    busy="skip",
    limit="20/h",
)

wakes.wake(
    "notes.daily",
    agent="chat.assistant",
    when=every("1d"),
    task="Summarise the notes I wrote yesterday in three bullet points. Today is {date}.",
    for_each=lambda event: get_user_model().objects.filter(note__isnull=False).distinct(),
    budget=1,
)
