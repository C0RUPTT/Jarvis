# Work shifts (HotSchedules) in your Apple Calendar

Jarvis can keep any calendar link copied into your Apple Calendar. For HotSchedules, without the
HotSchedules app, it goes: HotSchedules website → Google Calendar → Jarvis → Apple Calendar.
Every hour Jarvis checks the link and adds new shifts, moves changed ones and removes cancelled
ones, in a separate calendar called **Work**. When your schedule changes you get a quiet message
("+ Close Fri Dec 12 5-11pm"). Ask "when do I work this week?" any time.

It needs Jarvis's Apple Calendar connection (iCloud app-specific password), which also lets it read
your calendar.

## One-time setup (about 5 minutes)

1. **HotSchedules → Google.** On the HotSchedules website, turn on its Google Calendar sync
   (HotSchedules help: "HS Google Calendar Sync") and sign in with your Google account. Your shifts
   start appearing in a Google calendar.
2. **Get that calendar's private link.** Google Calendar's settings are only on the website (on
   iPhone: Safari → calendar.google.com → aA → Request Desktop Website). Open **Settings** (gear) →
   under **Settings for my calendars** tap the calendar with your shifts → **Integrate calendar** →
   copy **Secret address in iCal format** (it ends in `basic.ics`). Not the "Public address".
3. **Give it to Jarvis.** Paste it in a Telegram message to Jarvis: "Add this work schedule to my
   calendar: <link>". Jarvis checks it, copies the next 60 days of shifts, and says how many.
   Then delete that Telegram message: the link lets anyone read that calendar.

## Good to know

- Jarvis only ever changes events it created; your own events are never touched.
- How quickly a change shows up depends on HotSchedules updating Google and Google updating the
  link (can be a few hours), plus up to an hour for Jarvis. "Jarvis, check my work schedule" forces
  Jarvis's part.
- "Stop syncing my work schedule" removes the feed and its upcoming shifts.
- If Google's link is ever reset, Jarvis says it couldn't sync; copy the new secret address again.
- Works for any iCal link (school timetable, sports team...): give it a different name ("call it Gym").
