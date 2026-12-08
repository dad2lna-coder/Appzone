# Staffing Needs

App to eval transfers and identify scheduling holes.

Open [Staffing_Dashboard.html](Staffing_Dashboard.html). That file is markup only. It pulls in `css/dashboard.css` and the scripts below, in this order.

Download: [staffing-needs.zip](https://github.com/dad2lna-coder/Appzone/releases/download/staffing-needs-latest/staffing-needs.zip)

## Map

```
apps/staffing-needs/
├── Staffing_Dashboard.html    page markup
├── build.mjs                  copies the dashboard into dist/ for Pages
├── dev-server.mjs             local server for npm run dev
├── css/
│   └── dashboard.css          scrollbars, pulse
└── js/                        classic globals, load in this order
    ├── state.js               shared state, cleanStr
    ├── dates.js               Excel date conversion
    ├── normalize.js           column header matching
    ├── coverage.js            hour counts, chart, weekly matrix
    ├── overview.js            KPIs, alerts, gender, transitions
    ├── exclusions.js          NDO, inactive, and manual duty
    ├── sandbox.js             promotion placement
    ├── vacancies.js           outbound departures
    ├── explorer.js            raw sheet viewer
    ├── navigation.js          tabs, airport switch, redraw, clear
    └── ingest.js              drop zone, Excel/CSV load (loads last)
```

`ingest.js` stays last. It binds the drop zone as soon as it loads.

## Run locally

npm install

npm run dev

That serves this dashboard. It does not start the old Svelte placeholder.

## Build

npm run build

GitHub Pages runs that and publishes `dist/`. Launch opens the dashboard. The old Vite shell is no longer what gets deployed.

## Original idea

# Application: Staffing Needs

## Description

App to eval transfers and identify scheduling holes
