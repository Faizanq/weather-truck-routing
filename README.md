# Weather-aware truck routing

A React + Django app that helps a truck driver pick the safest route. Enter an origin, a destination, a departure time and the load weight. It returns three route options, checks the forecast at each checkpoint for the hour the truck will actually be there, rates the risk with the given wind/rain/snow and load rules, and recommends a route. The map shows every route, its checkpoints and ETAs, and a weather heatmap along the corridor with a 0–48 hour slider.

## Run it locally

Requirements: Python 3.12+, Node 20+.

```bash
# backend (http://127.0.0.1:8010)
python -m venv .venv && . .venv/bin/activate
pip install -r backend/requirements-dev.txt
cd backend && DJANGO_DEBUG=1 python manage.py runserver 127.0.0.1:8010

# frontend (http://localhost:5173, proxies /api to the backend)
cd frontend && npm install && npm run dev
```

No API keys are needed. Routing, geocoding and weather all use free public services.

Or the whole stack in Docker (nginx serving the React build, Django on gunicorn, Redis cache) at http://localhost:8080:

```bash
docker compose up --build
```

## Deploy (Vercel)

`vercel.json` builds the React app and serves Django from `api/index.py`, with `/api/*` rewritten to it. Set these environment variables on the project:

| Variable | Value |
|---|---|
| `DJANGO_SECRET_KEY` | any long random string (required; the API refuses to start without it) |
| `DJANGO_ALLOWED_HOSTS` | the deployment's host name, e.g. `my-app.vercel.app` (defaults allow `*.vercel.app`) |
| `NUM_PROXIES` | `1`, so rate limits use the client IP Vercel reports and not a header the client can set |
| `OPEN_METEO_API_KEY` | optional; uses Open-Meteo's paid endpoint for more than the free 600 locations a minute |
| `REDIS_URL` | optional; shares the route and weather caches and the rate limits across instances (otherwise per-process memory) |

Tests:

```bash
cd backend && python -m pytest      # risk rules, sampling, ETAs, ranking, weather parsing, API
cd frontend && npm test             # truck position and formatting helpers
```

## How it works

```
React (Vite, MUI, MapLibre)  ──POST /api/plan──▶  Django REST
                                              ├─ Valhalla      truck routes (weight-aware)
                                              ├─ OSRM          fallback if Valhalla is down
                                              ├─ Photon        place search
                                              └─ Open-Meteo    hourly wind, gusts, rain, snowfall
```

1. **Routes.** Valhalla's `truck` costing with the truck's gross weight (load plus 35,000 lb tare) and up to two alternates. On long lanes Valhalla often returns fewer than three, so extra candidates are made by routing through a point offset to either side of the fastest route's midpoint. A candidate is kept only if it shares under 85% of its length with every kept route and is at most 60% slower than the fastest. The public Valhalla server refuses trips whose ends are more than 1,500 km apart in a straight line, so longer trips are routed as truck legs of about 600 straight-line miles between waypoints on OSRM's fastest road path, and detours shift those waypoints sideways. Requests are paced to about one a second. If fewer than three distinct routes come back, the plan says so.
2. **Checkpoints and ETAs.** Valhalla gives a time for every maneuver. That time is spread over the maneuver's own shape points, so each vertex has an elapsed time and slow city stretches stay slow. Driver hours of service are then added (FMCSA, 49 CFR 395.3): a 30-minute break after 8 hours of driving and a 10-hour rest after 11, placed at the last checkpoint the driving clocks allow (`routing/domain/hos.py`, `routing/driver.py`; see *Driver stops* below). Every later ETA, and so every forecast lookup, moves by those stops. Checkpoints sit every 10, 25 or 50 miles (user's choice), plus the destination, each with its interpolated ETA.
3. **Weather at the ETA.** Batched Open-Meteo calls cover every checkpoint and heatmap cell, cached for 30 minutes. Rain is Open-Meteo's `rain` plus `showers`, because thunderstorm downpours are reported only as showers. Open-Meteo reports precipitation as the total over the hour *ending* at each timestamp, so a truck passing at 14:20 gets rain and snow from the 15:00 row and wind from the nearest hour. Open-Meteo weighs a multi-location request at (variables / 10) calls per location, so with 5 variables a location costs half a call (measured: 1,000 locations in a minute passed the 600-call limit, 1,500 did not). One plan spends at most 450 calls (`WEATHER_CALL_BUDGET`), about 900 locations. When checkpoints outnumber their share, forecast points are picked from the checkpoints themselves, greedily, so each checkpoint is within the smallest possible radius of one. A second request then re-reads, at its own position, every borrowed checkpoint whose reading or neighbours show anything above calm. Coast to coast at 10-mile spacing, calm checkpoints borrow from at most about 10 miles away, and active ones are re-read on the spot as far as the reserve (about 15% of the budget) allows.
4. **Risk.** See `backend/routing/domain/risk.py`. A checkpoint's level is the worst of wind (after the load rules), rain and snow.
5. **Recommendation.** Each stretch between two checkpoints takes the worse of its two endpoint levels, weighted by its miles. It also takes the worst weather found anywhere along it: the route is checked every 2 miles, at the truck's ETA, against every weather sample (checkpoint or heatmap grid) within a grid cell's reach. A storm that falls between two checkpoints still counts, and it is listed as a hazard on the route. Routes are ranked by fewest No Travel miles, then Severe miles, miles with no forecast (unknown could be anything, so it ranks worse than known High), High miles, mile-weighted average risk (Low = 0 … No Travel = 4), and finally travel time. In each danger tier, any amount beats none before amounts are compared, so rounding never hides a sliver of No Travel. Where one end of a stretch has no forecast, each half goes with its nearer checkpoint, so a known No Travel checkpoint next to a gap still counts. A checkpoint with no forecast is never counted as calm: the verdict is "go" only when the whole recommended route has a forecast, "caution" when part of it doesn't, and "unknown" when none of it does.
6. **Heatmap.** A grid over a 40-mile band around all routes (at most 300 cells; the grid is given at least 150 of the forecast budget, and short trips need fewer) gets a risk level for every hour from departure to the latest arrival (at most 168), all sent with the plan. Moving the slider writes each cell's level into MapLibre feature state, which only repaints: nothing is refetched and the map data is not re-tiled. The truck marker moves along the selected route to where it will be at that hour. Playback runs on animation frames, so the truck glides between hours while the heatmap steps once per forecast hour. The truck stands still through each driver stop (shown on the map as labelled callouts). The timeline is the trip: it ends when the selected route arrives, because weather after that changes nothing for the driver.

## Decisions and assumptions

- **Band edges.** The table's ranges share endpoints (for example rain 0.10–0.25 and 0.25–0.50). Each band includes its lower bound: 25 mph is Moderate, 0.25 in/hr is High. Rain above 1.00 and snow above 3.0 in/hr are No Travel because the table writes those cells as `>`, so exactly 1.00 / 3.0 stays Severe. Wind at 55 mph or more is No Travel (`≥55`).
- **Load rules.** Applied to the wind band only, with strict `>` as written: 45–54 mph with more than 30,000 lb is No Travel, and 35–44 mph with more than 40,000 lb is Severe.
- **Gusts count.** The brief's table uses sustained wind. Gusts push a high-sided trailer over, so they get their own bands 10 mph higher (Moderate 35, High 45, Severe 55, No Travel 65 mph) with the same load adjustment. This is our assumption, not the brief's.
- **Safety rule.** Dangerous or unknown conditions are never shown as safe. `tests/test_safety_invariants.py`, `test_route_and_ranking.py` (every combination of four checkpoint levels) and `frontend/src/safety.test.ts` hold it: "go" needs a full, calm forecast; missing weather is grey on the map and in the route bar, never transparent or green; a failed request clears the old plan; NaN or negative readings are no data.
- **No Travel outranks Severe.** The brief's preference list doesn't mention No Travel. It is ranked first, and if even the best route crosses No Travel the app says to delay rather than calling a route "best".
- **Travel time** is driving time plus required driver stops. Not modelled: the 14-hour on-duty window (never binding when time is only driving and breaks), the 60/70-hour weekly limit, sleeper-berth splits, fuel and loading stops. The driver is assumed fresh at departure.
- **Driver stops are planned, not patched (`routing/driver.py`).** For each route, the stops come from one search over the whole trip. A state is (checkpoint, clock time, driving since the last 10-h rest, driving since the last 30-min break, hours off duty in a row). From each state the driver may drive to the next checkpoint if both legal clocks allow it, take a 30-min break, or wait one hour; ten hours off duty in a row are the rest. A plan is scored in order: No Travel miles driven, Severe, unknown, High, then hours parked where No Travel is forecast, then arrival time. Mile-weighted risk only breaks ties, so the truck never waits for Low or Moderate weather (`test_moderate_weather_never_costs_a_wait`). Each stop says why it is there: `law` (required there by the driving clocks), `weather` (driving on instead would meet No Travel, Severe, High or a stretch with no forecast; `avoids` and `avoids_mile` name it), or `time` (the 10-h rest taken when the 30-min break fell due, so one stop covers both and the trip arrives sooner). Total stopped time is capped at the legal stops plus 24 h.
  - *Why a search, not rules.* Rules applied in turn (legal stops first, then waits, then moving rests out of storms) cannot see that taking the rest early lets a storm pass while the driver sleeps. The search compares every legal way of stopping.
  - *What "best" means, exactly.* The best plan among all plans that stop at checkpoints in 30-min steps, given the forecast. Two states are merged only when they are at the same checkpoint at the same moment and one is no worse so far, has used no more of either driving clock and has been off duty at least as long; then it can copy anything the other does, so nothing better is lost. `tests/test_driver_optimal.py` checks this against brute force (every combination of stops, scored through the real scheduler and ranking code) on small trips, with and without a required break; removing the wait action makes it fail.
  - *What it is not.* It plans on one forecast taken as certain, and it only stops or goes: it does not turn back or switch routes mid-trip. Stops are at checkpoints (towns every 10–50 mi), not at any mile.
- **Departure hold.** When the best route still meets Severe or No Travel after the stops are planned, the plan tries later departures hour by hour, up to 24 hours, on the forecasts already fetched, and suggests the first one whose best route avoids both without more unforecast miles.
- **Departure** must be within the next 7 days and carry a timezone offset. The heatmap starts at the departure time itself, so slider hour 0 is the moment the truck leaves. Checkpoints past the forecast range show "No forecast".
- **Demo storm.** Live weather is often calm, so the form has a "Demo storm" switch. It replaces the forecast with a synthetic storm on the direct line between the endpoints, so every risk level and the avoidance logic can be seen. The UI labels it as not a real forecast.
- **OSRM fallback** uses a car profile with no truck restrictions, and the route card marks it "car routing".
- **Guard rails not in the brief.** Load is capped at 80,000 lb (US gross limit); departures up to an hour in the past are accepted; a place field also takes raw `lat, lon`; the API throttles plans to 20 and place searches to 60 a minute per client, and stops hunting for alternate routes after 35 s so the whole plan fits a serverless timeout.

## UI

Built with MUI on one theme (`frontend/src/theme.ts`): a dark navy palette with a turquoise accent and DM Sans, bundled locally, so the map, panels and popups read as one product. Form fields, the date-time picker (MUI X, limited to the 7-day forecast window), route cards, the checkpoint table and the slider are all MUI components. Risk colours are tuned to stay readable on navy, and each chip picks a dark or light text colour for contrast. Vendor code is split into separate chunks (React, MUI, MapLibre) that browsers cache between deploys.

## Project layout

```
backend/
  routing/domain/      pure logic: risk.py, route.py (sampling, ETAs), ranking.py, hos.py, corridor.py, geo.py
  routing/services/    Valhalla/OSRM routing, Photon geocoding, Open-Meteo + demo weather
  routing/driver.py    driver-stop search (breaks, rests, weather waits)
  routing/planner.py   builds a plan from the pieces above
  routing/serializers.py  request validation (/api/plan)
  routing/views.py     /api/plan, /api/geocode, /api/health
  tests/
frontend/src/
  components/          TripForm, PlaceInput, RoutePanel, TimeSlider, TripMap
  theme.ts             MUI theme: palette, type, spacing
  api.ts, risk.ts
docker-compose.yml     redis + backend (gunicorn) + frontend (nginx)
```

## Limits

- **Sampling resolution.** On very long trips at 10-mile spacing, calm checkpoints may borrow a forecast from up to about 10 miles away (±mi in the table, and a note). A storm that is invisible at every nearby sample, with no rain or wind around it, could still be missed. Forecast models themselves resolve roughly 3–13 km (HRRR 3 km for the first 48 h in the US, GFS 13 km after).
- **Not modelled:** ice and visibility; turning back or re-routing mid-trip (the driver waits, never retreats); the 14-hour on-duty window, which a long weather wait would in reality also consume.

The free public routing servers have no SLA and rate limits of about one request a second, so a plan takes 1–5 seconds (up to about 30 seconds coast to coast) and full results are cached for an hour. Open-Meteo's free tier allows 600 location reads a minute, 5,000 an hour and 10,000 a day, and a plan spends up to 450 of those calls, so heavy testing can run it out; set `OPEN_METEO_API_KEY` to lift that. Without `REDIS_URL`, caches and rate limits live in each server process's memory, so on serverless hosting they aren't shared between instances. A production version would self-host Valhalla and use a commercial weather feed with severe-weather alerts.
