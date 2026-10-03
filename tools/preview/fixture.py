# Fictional calendar around "now" (10:40 today), run through the real calmodel; writes data.js.
import json, sys, time
sys.path.insert(0, sys.argv[1])
from omapill import calmodel as cm
from datetime import date
today = date.today().isoformat()
now = cm.wall(today, "10:40")
def t(i, title, day, s, e, cal, color, loc="", rem=(10,)):
    k = cm.add_days(today, day)
    return {"key": "e%d" % i, "id": "e%d" % i, "title": title, "allDay": False, "start": cm.wall(k, s), "end": cm.wall(k, e),
            "startDate": None, "endDate": None, "calendarId": cal, "calendar": cal, "color": color, "location": loc,
            "join": "https://meet.google.com/x", "link": "https://calendar.google.com/x", "reminders": list(rem), "recurring": False}
def a(i, title, day, days, cal, color, rem=()):
    k = cm.add_days(today, day)
    return {"key": "a%d" % i, "id": "a%d" % i, "title": title, "allDay": True, "start": None, "end": None, "startDate": k,
            "endDate": cm.add_days(k, days), "calendarId": cal, "calendar": cal, "color": color, "location": "", "join": "",
            "link": "https://calendar.google.com/y", "reminders": list(rem), "recurring": False}
W, F, H, P = "#7986cb", "#f6bf26", "#33b679", "#e67c73"
ev = [a(1, "School field trip", 0, 1, "Family", F), t(2, "Team standup", 0, "10:30", "10:50", "Work", W, "Google Meet"),
      t(3, "Design review", 0, "10:45", "11:30", "Work", W, "Room 4B"), t(4, "Lunch with Alex", 0, "12:30", "13:30", "Work", W, "Downtown"),
      t(5, "Gym", 0, "18:00", "19:00", "Health", H), t(6, "Climbing", -1, "19:00", "22:00", "Hobby", P, "Downtown"),
      a(7, "Beach weekend", 3, 3, "Family", F, rem=(900,))]
for d in range(-20, 25):
    if d % 7 in (1, 3) and d != 0: ev.append(t(100 + d, "Team standup", d, "10:30", "10:50", "Work", W))
    if d % 5 == 2: ev.append(t(200 + d, "Dentist" if d % 2 else "Pharmacy pickup", d, "15:00", "15:30", "Health", H))
    if d % 7 == 6: ev.append(t(300 + d, "Climbing", d, "19:00", "22:00", "Hobby", P))
    if d % 9 == 4: ev.append(t(400 + d, "School night", d, "18:00", "19:00", "Family", F))
ev.sort(key=lambda e: (e["start"] or cm.midnight(e["startDate"])))
view = cm.month_view(today[:7], ev, now)
view["calendars"] = [{"id": c, "name": c, "color": col, "writable": True} for c, col in (("Work", W), ("Family", F), ("Health", H))]
snap = {"calendarView": view, "calendarBar": cm.bar(ev, now, 15), "calendarStatus": "Updated", "calendarUpdated": now,
        "calendarCanWrite": True, "settings": {}, "connected": True, "approvals": [], "messages": [],
        "weather": {"temp": 71, "code": 1, "day": True}, "now": now}
open("data.js", "w").write(".pragma library\nvar snapshot = " + json.dumps(snap) + ";\nvar nowMs = " + str(int(now * 1000)) + ";\n")
print(snap["calendarBar"])
