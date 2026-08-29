# NutriWizard 🪄

A wizarding-world–themed nutrition and habit tracker built with Flask and
vanilla JS. Track meals, water, and weight; get a personalized calorie and
protein target; compete with your Hogwarts house; and (optionally) snap a
photo of your food for an AI estimate.

<br/>

## Features

- **Accounts** — email/password signup, or one-click **Sign in with Google**
- **Dashboard** — daily calorie/protein progress, water tracker, streaks, missions
- **Meals** — log food and see today's calories, protein, carbs, and fat
- **Vision Spell** — upload a food photo for an AI nutrition estimate (mock data
  until you add an API key)
- **Progress** — weight history chart, weekly summaries
- **Calendar** — browse past days' logged meals
- **House Battle** — house leaderboard and point contributions
- **Achievements** — streak- and habit-based badges
- **AI Coach** — a simple rules-based nutrition assistant
- **Profile & Settings** — age/weight/height/goal/activity, water goal, dark/light
  theme, units, notifications

Personal stats (age, weight, height, goal, activity level) are set on the
**Profile** page after signup, not during it — signup only asks for the
essentials (name, house, username, email, password).

<br/>

## Quick start

```bash
# 1. Clone and enter the project
git clone <your-fork-url> nutriwizard
cd nutriwizard

# 2. Create a virtual environment (recommended)
python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. (Optional) configure environment variables
cp .env.example .env
# edit .env with your values — everything is optional, see below

# 5. Run it
python app.py
```

The app is now running at **http://127.0.0.1:5000**. A local SQLite database
is created automatically at `data/nutriwizard.db` on first run — no setup
needed.

> By default the interactive debugger is **off**. To enable it during local
> development, set `FLASK_DEBUG=1`. Never enable it in a real deployment.

<br/>

## Environment variables

All optional — copy `.env.example` to `.env` and fill in only what you need.
If `python-dotenv` is installed (it's in `requirements.txt`), `.env` loads
automatically; otherwise `export` the same variables in your shell.

| Variable | Purpose | If unset |
|---|---|---|
| `SECRET_KEY` | Signs session cookies | Falls back to an insecure dev key — **always set a real one in production** |
| `FLASK_DEBUG` | `1`/`true` enables the interactive debugger + auto-reload | Off (safe default) |
| `GOOGLE_CLIENT_ID` | Enables "Sign in with Google" ([setup guide](#sign-in-with-google)) | Google button explains it isn't configured |
| `OPENWEATHER_API_KEY` | Real weather on the dashboard ([get a key](https://openweathermap.org/api)) | Shows clearly-labeled sample weather |
| `WEATHER_CITY` | City for the weather widget | `Bardhaman` |
| `FOOD_RECOGNITION_API_KEY` | Real AI food recognition for Vision Spell | Uses a built-in mock recognizer |
| `NUTRITION_API_KEY` | Real nutrition lookups | Uses built-in mock nutrition data |

<br/>

## Sign in with Google

1. Go to the [Google Cloud Console credentials page](https://console.cloud.google.com/apis/credentials).
2. Create an **OAuth 2.0 Client ID** of type **Web application**.
3. Under **Authorized JavaScript origins**, add the URL you run this app on
   (e.g. `http://localhost:5000`, and your real domain once deployed).
4. Set `GOOGLE_CLIENT_ID` to the client ID it gives you.

New Google sign-ins are auto-created with a randomly assigned house (you can
change it anytime in Profile) and no password — they always sign in via
Google. Existing email/password accounts are unaffected.

<br/>

## Project structure

```
nutriwizard/
├── app.py                  # Flask app: routes, API endpoints, DB schema/logic
├── requirements.txt
├── .env.example             # Documents every supported env var
├── data/                    # SQLite DB lives here (git-ignored)
├── static/
│   ├── css/style.css        # App styling (dark + light theme via CSS vars)
│   ├── css/icons.css
│   ├── js/animation.js      # Scroll-reveal + starfield background
│   └── uploads/             # User-uploaded food photos (git-ignored)
└── templates/
    ├── base.html            # Shared shell (sidebar, topbar) for logged-in pages
    ├── landing.html, login.html, signup.html
    └── dashboard.html, meals.html, vision.html, progress.html,
        calendar.html, achievements.html, house_battle.html,
        coach.html, profile.html, settings.html
```

The database schema is defined and auto-migrated in `app.py` (see `SCHEMA`
and `_migrate_schema`) — you never need to run migrations by hand.

<br/>

## Tech stack

- **Backend:** Flask, SQLite (via `sqlite3`, no ORM)
- **Frontend:** Server-rendered Jinja templates, vanilla JS, hand-written CSS
  (no build step, no frontend framework)
- **Auth:** Password hashing via Werkzeug; optional Google OAuth via Google
  Identity Services + server-side token verification

<br/>

## Notes on calorie/protein math

Calorie goals use the Mifflin-St Jeor equation (BMR × activity factor,
adjusted for goal):

- Activity factors: sedentary 1.2, light 1.375, moderate 1.55, active 1.725
- Goal adjustment: Lose Weight −500 kcal, Maintain 0, Build Muscle +300 kcal
- Clamped to a safe 1200–5000 kcal range

Protein target is ~1.6g per kg of bodyweight, a standard general-fitness
recommendation. Until a person fills in their stats on the Profile page,
they default to a flat 2000 kcal goal.

<br/>

## Deploying

The built-in `python app.py` server is for local development only (Flask
prints this warning itself). For a real deployment, run it behind a
production WSGI server, e.g.:

```bash
pip install gunicorn
gunicorn -w 4 -b 0.0.0.0:8000 app:app
```

...and set `SECRET_KEY` to a real random value, `FLASK_DEBUG` unset/`0`, and
put it behind HTTPS (required for Google Sign-In to work outside
`localhost`).

<br/>

## License

MIT — see [LICENSE](./LICENSE).
