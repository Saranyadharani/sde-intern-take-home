# Alcovia Tool Service

This project is a small FastAPI service for the eight tools in the assignment. It uses the supplied JSON files and does not connect to a language model.

## Run it

After installing the packages listed in `requirements.txt`, start the service with:

```powershell
python app.py
```

Open `http://127.0.0.1:8000/docs` to try the endpoints in Swagger.

Run the tests with:

```powershell
python -m unittest discover -s tests -v
```

## Explaination 
https://www.loom.com/share/4c4d63deb07a400c98d556d1a610e9d6

## Notes from working with the data

I used `meta.json.now` as the current time throughout. That matters for sessions such as S006, which is marked scheduled even though it has already happened, and S007, whose `Z` timestamp converts to 11:30 a.m. IST—less than 12 hours away. S009 is cancelled despite having a future date, so it appears only when no session status filter is used. S057 is duplicated in the source; the service returns it once. S068 falls within the winter break, so moving a session into that period is refused.

Some session records contain staff notes that should not be shown to families. In particular, notes on S010 and S012 stay out of tool responses; only family-safe summaries are returned.

I also normalised the whitespace and casing in ST011's name to display “Aarav Khanna,” and made student-ID matching handle the lowercase ID in progress entry L010. Progress dates written as `DD/MM/YYYY` are read day-first and returned in ISO format.

L057 says a milestone is still pending, while ST002's roadmap marks it done. I kept those records separate rather than guessing which one is correct. The FAQ data has similar conflicts: F017 and F018 are newer versions of F002 and F003, so searches use the most recently updated duplicate. Internal FAQs are available only to coaches.

ST013 is marked paused, but the data does not say that this removes access, so the usual role-based access rules still apply. ST015 has no roadmap yet; roadmap requests return `not_found`, and progress requests return an empty list.

## Assumptions

- A paused status is shown to callers but does not, by itself, block access or actions.
- Roadmap and progress records are independent sources; the service does not reconcile contradictions between them.
