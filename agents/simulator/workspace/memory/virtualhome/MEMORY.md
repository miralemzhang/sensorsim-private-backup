# virtualhome domain knowledge

## Coupling: Elderly ADL Patterns



**Morning routine (6:00–9:00 AM):** Typically includes WAKEUP, bathroom hygiene (faucet use, door transitions), kitchen activity (fridge/kettle/cabinet access), and leisure reading. Expect 2–4 door events and 3–6 appliance events (kettle, faucet, light/lamp switches). PIR motion should show sustained activity in bathroom and kitchen with 1–2 minute gaps between room transitions.

**Meal preparation (11:30 AM–1:00 PM, 5:00–7:00 PM):** Fridge/cabinet OPEN/CLOSE cycles, kettle/stove SWITCHON, and extended standing. Expect 4–8 appliance events per meal, with door transitions between kitchen and dining areas. PIR cooldown should be set ≥15 sec to avoid false re-triggers during brief pauses while cooking.

**Hygiene and grooming:** Bathroom door OPEN/CLOSE, faucet SWITCHON/OFF cycles (2–4 per session). Typically 5–10 minutes duration. PIR motion concentrated in bathroom; expect 1–2 motion events per hygiene session.

**Leisure and sedentary activity:** TV/computer SWITCHON, reading (book GRAB), SIT posture. Expect minimal door events (0–1) and 1–2 appliance events. PIR motion should show long quiescent periods (5–30 minutes) with occasional brief motion (e.g., posture shifts). Use pir_off_delay_sec ≥30 sec to avoid spurious OFF events during sedentary reading/TV watching.

**Night-time wandering (10:00 PM–6:00 AM):** Irregular bathroom visits, brief kitchen trips, and SLEEP periods. Expect 1–3 door events per night, with 30–120 minute gaps between motion events. PIR cooldown should be ≥20 sec to prevent false re-triggers from slow, deliberate elderly movements during nighttime navigation.

## Field: verb_durations (elderly)

Elderly residents move and act more slowly than younger adults. Recommended overrides: **walk: 10–15 sec** (vs. default 5 sec; elderly gait ~0.9–1.2 m/s), **open/close: 2–3 sec** (vs. 1.5 sec; reduced dexterity), **grab: 3–4 sec** (vs. 2 sec; slower reach and grasp), **drink: 5–6 sec** (vs. 4 sec; careful sipping), **eat: 90–120 sec** (vs. 60 sec; slower chewing). SLEEP duration typically 6–8 hours (21600–28800 sec) for realistic night-time scenarios.

## Field: pir_cooldown_sec

Elderly residents exhibit slower, more deliberate motion with frequent pauses. Recommended range: **15–25 sec** for typical elderly ADL. Values <10 sec risk false re-triggers during brief pauses (e.g., standing still while thinking, slow reaching). Values >30 sec may miss legitimate brief motion events (e.g., shifting weight while standing). For night-time wandering, use ≥20 sec to account for slow, cautious movement.

## Field: pir_off_delay_sec

Delay between last detected motion and PIR OFF event. For elderly residents engaged in sedentary activities (reading, TV watching, sitting), use **30–60 sec** to avoid spurious OFF events during brief pauses or posture shifts. For active ADL (cooking, hygiene), use **15–30 sec**. Night-time scenarios may use **20–40 sec** to account for slow transitions between rooms and brief stationary periods.

## Coupling: Smart-Home Sensor Event Patterns

**Motion–door–appliance correlation:** Kitchen activity (meal prep) should show: (1) PIR motion ON in kitchen, (2) fridge/cabinet OPEN event, (3) appliance (kettle/stove) SWITCHON, (4) faucet SWITCHON, (5) PIR motion OFF after 5–15 min. Bathroom hygiene: (1) door OPEN, (2) faucet SWITCHON, (3) PIR motion ON, (4) faucet SWITCHOFF, (5) door CLOSE, (6) PIR motion OFF. Bedroom SLEEP: (1) door CLOSE, (2) light/lamp SWITCHOFF, (3) PIR motion OFF (or minimal motion for 6–8 hours).

**Sensor timing constraints:** Door events should precede or coincide with motion events (entering a room). Appliance SWITCHON should follow motion detection in the same room. Appliance SWITCHOFF may occur before PIR OFF (e.g., kettle off but resident still in kitchen). Avoid simultaneous door OPEN and CLOSE events in different rooms within <2 sec (unrealistic for single elderly resident).

## Coupling: motion

**PIR motion sensor events for elderly ADL:** Motion ON/OFF events should correlate with room transitions and activity intensity. For elderly residents, expect: (1) motion ON when entering a room, (2) sustained motion during active ADL (cooking, hygiene, walking), (3) motion OFF after 30–60 sec of inactivity (sedentary reading/TV). Avoid false re-triggers by setting pir_cooldown_sec ≥15 sec. Night-time motion should show 1–3 brief events (bathroom visits) with 30–120 min gaps between them.

## Coupling: door

**Door contact sensor events:** Door OPEN/CLOSE events should precede motion detection when entering a room (e.g., front_door OPEN → motion ON in hallway/kitchen). Bathroom and bedroom doors should show 2–4 OPEN/CLOSE cycles per day for elderly residents. Door events should NOT occur simultaneously in different rooms within <2 sec (single resident constraint). Expect 8–15 door events per 24-hour period for typical elderly ADL.

## Coupling: device

**Appliance on-off events (device sensor family):** Appliance SWITCHON events should follow motion detection in the same room (e.g., motion ON in kitchen → fridge OPEN → kettle SWITCHON). Appliance SWITCHOFF may occur before motion OFF (resident still in room but appliance idle). Expect 8–20 appliance events per 24-hour period for elderly residents: kettle/stove (4–6 per day), fridge/cabinet (6–10), lights/lamps (2–4), TV/computer (1–3). Appliance events should cluster during meal times and morning/evening routines.

## Field: signal_sample_hz

**Sampling rate for smart-home sensor traces:** For elderly ADL studies, 1 Hz (default) matches typical CASAS-style datasets and captures door/appliance events with sufficient granularity. Use 0.5 Hz for low-cost systems with coarse event logging. Use 2–5 Hz if sub-second appliance state transitions or brief motion bursts need resolution. Avoid >10 Hz unless analyzing high-frequency motion patterns (e.g., gait analysis).

## Field: total_duration_s

**Total simulation duration for elderly ADL traces:** For realistic 24-hour elderly resident patterns, use 86400 sec (24 hours). For shorter studies (morning routine only), use 10800–14400 sec (3–4 hours). For multi-day behavioral diversity, use 172800–259200 sec (2–3 days). Ensure duration is long enough to capture at least one complete sleep cycle (6–8 hours) and 2–3 meal preparation events for realistic ADL variation.

## Coupling: apartment

**Default apartment layout for elderly ADL simulation:** The apartment scene includes kitchen, livingroom, bedroom, and bathroom. For elderly residents living alone, expect: (1) morning routine in bathroom + kitchen (6–9 AM), (2) meal prep in kitchen (11:30 AM–1:00 PM, 5–7 PM), (3) leisure in livingroom (TV/reading), (4) night-time sleep in bedroom (10 PM–6 AM). Door transitions between rooms should be realistic (2–5 sec walk time). Appliance availability: kettle/stove/faucet (kitchen), lamp/TV/computer (livingroom/bedroom), fridge/cabinet/microwave/oven/dishwasher (kitchen). Sensor placement: motion sensors in all rooms, door sensors on bedroom/bathroom/front_door, appliance sensors on kettle/stove/fridge/TV/lamp.
