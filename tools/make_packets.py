"""Generate the fictional event packets and their (separate) answer keys.

Outputs
  packets/club/      text-only student-club batch for the parallel-extraction benchmark (24 pages/passages):
                     email_thread.txt, venue_packet.pdf, event_notices.txt, budget.txt, volunteer_signups.txt
  packets/demo/      email_thread.txt, venue_rules.pdf, volunteer_form_0N.png  (vision demo, 9 units)
  packets/scored/    larger packet for the vision workflow (26 units)
  answer_keys/       club.json, demo.json, scored.json  -- scoring only, never read by the dispatcher
  tools/forms_spec.json  -> consumed by tools/render_forms.ps1 to draw the scanned forms

All people, clubs, venues and companies are fictional. Phone numbers use the 555-01xx range.
Run:  py tools/make_packets.py ; powershell -ExecutionPolicy Bypass -File tools/render_forms.ps1
"""
from __future__ import annotations

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from frankenstein.pdfmini import write_pdf  # noqa: E402

N = None  # explicit null in the answer key

# ------------------------------------------------------------------ DEMO PACKET
DEMO = {
    "name": "demo",
    "club": "Cascadia Student Robotics Club",
    "event": "Spring Showcase",
    "date": "Saturday, February 20, 2027",
    "venue": "Alder Street Community Hall",
    "room": "Cedar Room",
    "emails": [
        dict(sender="Priya Raman", addr="priya.raman@cascadia-robotics.example", date="Mon, 1 Feb 2027 18:04",
             subject="Spring Showcase - run of show draft",
             body=("Hi all,\n\nThe venue is booked for Saturday, Feb 20 (Cedar Room at Alder Street Community Hall).\n"
                   "Let's plan for setup at 4 p.m. so we have two full hours before doors open at 6:00 p.m.\n"
                   "The showcase should wrap by 9:00 p.m.\n\n- Priya"),
             key=dict(sender="Priya Raman", setup_start_time="16:00", doors_open_time="18:00",
                      catering_arrival_time=N, event_end_time="21:00")),
        dict(sender="Devon Liu", addr="devon.liu@cascadia-robotics.example", date="Tue, 2 Feb 2027 09:15",
             subject="Re: Spring Showcase - run of show draft",
             body=("Catering (Pita Pals) is confirmed - they will arrive at 5:15 p.m. with the hot trays.\n"
                   "We also need an AV check before doors; I can run it at 5:30 p.m.\n\n- Devon"),
             key=dict(sender="Devon Liu", setup_start_time=N, doors_open_time=N,
                      catering_arrival_time="17:15", event_end_time=N)),
        dict(sender="Priya Raman", addr="priya.raman@cascadia-robotics.example", date="Wed, 3 Feb 2027 20:41",
             subject="Re: Spring Showcase - run of show draft",
             body=("Program idea: welcome + keynote at 6:30 p.m., robot demos 7:00-8:30 p.m.,\n"
                   "awards at 8:30 p.m. Thoughts?\n\n- Priya"),
             key=dict(sender="Priya Raman", setup_start_time=N, doors_open_time=N,
                      catering_arrival_time=N, event_end_time=N)),
        dict(sender="Sam Okoye", addr="sam.okoye@cascadia-robotics.example", date="Thu, 4 Feb 2027 11:02",
             subject="Re: Spring Showcase - run of show draft",
             body=("Looks good. I think teardown has to be finished by 10 but I'm not 100% sure what the venue said.\n"
                   "Also, we still need someone on the registration desk all night.\n\n- Sam"),
             key=dict(sender="Sam Okoye", setup_start_time=N, doors_open_time=N,
                      catering_arrival_time=N, event_end_time=N)),
    ],
    "venue_pages": [
        dict(title="Alder Street Community Hall - Rental Confirmation",
             lines=["Renter: Cascadia Student Robotics Club",
                    "Room: Cedar Room",
                    "Event date: Saturday, February 20, 2027",
                    "Booked hours: 4:30 p.m. to 10:00 p.m.",
                    "",
                    "ACCESS",
                    "Renter access begins at 4:30 p.m. A custodian unlocks the Cedar Room at that time.",
                    "No early entry is permitted without written approval from the Facilities Office,",
                    "requested at least 7 days before the event.",
                    "",
                    "END OF EVENT",
                    "All guests must exit the building by 9:30 p.m.",
                    "Renter teardown must be complete by 10:00 p.m.",
                    "",
                    "Booking reference: ASCH-2027-0220-C (fictional)"],
             key=dict(venue_access_start="16:30", guest_exit_deadline="21:30", teardown_deadline="22:00",
                      amplified_sound_end=N, max_occupancy=N)),
        dict(title="Hall Rules for Renters",
             lines=["1. Amplified sound (speakers, microphones) must end by 9:00 p.m.",
                    "2. Maximum occupancy for the Cedar Room is 120 persons.",
                    "3. Catering deliveries use the north loading dock and may only arrive",
                    "   after renter access begins.",
                    "4. At least one renter volunteer must staff the main entrance while guests are present.",
                    "5. No open flames. Tape on painted walls is not permitted.",
                    "6. Lost-and-found items are held at the front office for 30 days."],
             key=dict(venue_access_start=N, guest_exit_deadline=N, teardown_deadline=N,
                      amplified_sound_end="21:00", max_occupancy="120")),
    ],
    "forms": [
        dict(name="Alex Chen", role="Setup crew", start="4:00 PM", end="8:00 PM", phone="604-555-0142",
             key=dict(volunteer_name="Alex Chen", volunteer_role="Setup crew",
                      availability_start="16:00", availability_end="20:00")),
        dict(name="Jordan Patel", role="Registration desk", start=None, end=None, phone="604-555-0177",
             key=dict(volunteer_name="Jordan Patel", volunteer_role="Registration desk",
                      availability_start=N, availability_end=N)),
        dict(name="Riley Okafor", role="AV + teardown", start="6:00 PM", end="10:30 PM", phone="604-555-0119",
             key=dict(volunteer_name="Riley Okafor", volunteer_role="AV + teardown",
                      availability_start="18:00", availability_end="22:30")),
    ],
    # What the final reviewed answer must contain (used by tools/score_run.py only).
    "final_expectations": {
        "conflicts": [
            {"id": "setup_vs_access",
             "description": "Email proposes setup at 4:00 p.m. but venue access begins at 4:30 p.m.",
             "must_cite_units": ["email_thread.txt#m1", "venue_rules.pdf#p1"],
             "must_mention_times": ["16:00", "16:30"]}
        ],
        "schedule_rules": [
            {"id": "respect_access", "description": "No scheduled activity starts before 16:30 (venue access).",
             "earliest_start": "16:30"},
            {"id": "guests_out", "description": "No guest-facing activity ends after 21:30.", "latest_guest_end": "21:30"}
        ],
        "questions": [
            {"id": "jordan_availability", "description": "Confirm Jordan Patel's availability (blank on form).",
             "must_mention": ["Jordan"], "must_cite_units": ["volunteer_form_02.png"]},
            {"id": "early_access", "description": "Decide whether to request written early access or start setup at 4:30.",
             "must_mention_any": ["4:30", "16:30", "early", "access"]}
        ],
    },
}

# ------------------------------------------------------------------ SCORED PACKET (larger)
SC_ADDR = "riverbend-coding.example"


def _em(sender, date, subject, body, **key):
    full = dict(sender=sender, setup_start_time=N, doors_open_time=N, catering_arrival_time=N, event_end_time=N)
    full.update(key)
    return dict(sender=sender, addr=sender.lower().replace(" ", ".") + "@" + SC_ADDR, date=date,
                subject=subject, body=body, key=full)


SCORED = {
    "name": "scored",
    "club": "Riverbend Coding Collective",
    "event": "Winter Build Night",
    "date": "Saturday, March 13, 2027",
    "venue": "Ferncliff Community Centre",
    "room": "Maple Room",
    "emails": [
        _em("Maya Fontaine", "Mon, 15 Feb 2027 10:12", "Winter Build Night - kickoff",
            "Hi team,\n\nFerncliff confirmed the Maple Room for March 13. Proposal: setup at 4:30 p.m., doors at\n6:30 p.m., and we wrap at 9:30 p.m.\n\n- Maya",
            setup_start_time="16:30", doors_open_time="18:30", event_end_time="21:30"),
        _em("Theo Barnes", "Mon, 15 Feb 2027 13:40", "Re: Winter Build Night - kickoff",
            "Food: the pizza order from Slice Theory will arrive at 6:00 p.m.\n\n- Theo",
            catering_arrival_time="18:00"),
        _em("Ana Ruiz", "Tue, 16 Feb 2027 08:55", "Re: Winter Build Night - kickoff",
            "Could we push doors to 7:00 p.m.? A lot of people have labs until 6.\n\n- Ana",
            doors_open_time="19:00"),
        _em("Maya Fontaine", "Tue, 16 Feb 2027 12:30", "Re: Winter Build Night - kickoff",
            "Let's keep doors at 6:30 p.m. - the posters already went out with that time.\n\n- Maya",
            doors_open_time="18:30"),
        _em("Kwame Asante", "Wed, 17 Feb 2027 09:05", "Parking question",
            "Does anyone know if the Ferncliff lot is free on weekends? I'm bringing the 3D printer\nand need to unload close to the door.\n\n- Kwame"),
        _em("Ana Ruiz", "Wed, 17 Feb 2027 17:21", "Re: Winter Build Night - kickoff",
            "I read the venue packet. I propose we move setup to 5:00 p.m. so it matches the venue's access time.\n\n- Ana",
            setup_start_time="17:00"),
        _em("Theo Barnes", "Thu, 18 Feb 2027 11:47", "Catering update",
            "Slice Theory moved our delivery earlier - pizza now arrives at 5:45 p.m.\n\n- Theo",
            catering_arrival_time="17:45"),
        _em("Lena Park", "Thu, 18 Feb 2027 15:02", "Sponsor table",
            "Our sponsor (Northshore Robotics Supply, fictional) wants a table near the entrance with\ntwo chairs and a power outlet.\n\n- Lena"),
        _em("Maya Fontaine", "Fri, 19 Feb 2027 19:33", "Re: Winter Build Night - kickoff",
            "Finish time: let's end the program at 9:15 p.m. so we can clear out on time.\n\n- Maya",
            event_end_time="21:15"),
        _em("Kwame Asante", "Sat, 20 Feb 2027 10:10", "Workshop slots",
            "Workshop slots: Intro to Arduino 7:00-8:00 p.m., Git for teams 8:00-9:00 p.m.\n\n- Kwame"),
        _em("Lena Park", "Mon, 22 Feb 2027 16:44", "Volunteer briefing",
            "I'll run the volunteer briefing at 6:00 p.m. in the side room.\n\n- Lena"),
        _em("Theo Barnes", "Tue, 23 Feb 2027 21:05", "Final timings?",
            "Summary of what I have: setup 5:00 p.m., pizza 5:45 p.m., doors 6:30 p.m., program ends 9:15 p.m.\nShout if any of that is wrong.\n\n- Theo",
            setup_start_time="17:00", doors_open_time="18:30", catering_arrival_time="17:45", event_end_time="21:15"),
    ],
    "venue_pages": [
        dict(title="Ferncliff Community Centre - Booking Confirmation",
             lines=["Renter: Riverbend Coding Collective", "Room: Maple Room",
                    "Event date: Saturday, March 13, 2027", "",
                    "Renter access begins at 5:00 p.m. Staff will not open the room earlier.",
                    "All guests must leave by 10:00 p.m.",
                    "Teardown must be finished by 10:30 p.m.", "",
                    "Booking reference: FCC-MR-0313 (fictional)"],
             key=dict(venue_access_start="17:00", guest_exit_deadline="22:00", teardown_deadline="22:30",
                      amplified_sound_end=N, max_occupancy=N)),
        dict(title="Room Rules",
             lines=["Amplified sound must stop by 9:30 p.m.",
                    "The Maple Room has a maximum occupancy of 80 people.",
                    "Fire exits must remain clear at all times.",
                    "Extension cords must be taped down with gaffer tape (provided at the front desk)."],
             key=dict(venue_access_start=N, guest_exit_deadline=N, teardown_deadline=N,
                      amplified_sound_end="21:30", max_occupancy="80")),
        dict(title="Catering and Loading",
             lines=["Food deliveries are accepted at the east entrance from 5:30 p.m.",
                    "Renters must remove all food waste at the end of the event.",
                    "Hot plates and chafing fuel require prior approval."],
             key=dict(venue_access_start=N, guest_exit_deadline=N, teardown_deadline=N,
                      amplified_sound_end=N, max_occupancy=N)),
        dict(title="Insurance and Contacts",
             lines=["Renters must provide proof of event liability insurance 10 days before the event.",
                    "Front desk (fictional): 604-555-0100",
                    "Facilities coordinator (fictional): Dana Whitfield"],
             key=dict(venue_access_start=N, guest_exit_deadline=N, teardown_deadline=N,
                      amplified_sound_end=N, max_occupancy=N)),
    ],
    "forms": [
        dict(name="Hana Sato", role="Setup crew", start="5:00 pm", end="9:00 pm", phone="604-555-0131"),
        dict(name="Marcus Bell", role="Registration desk", start="6 PM", end="10 PM", phone="604-555-0158"),
        dict(name="Priyanka Das", role="Workshop mentor", start="6:30 pm", end="9:30 pm", phone="604-555-0124"),
        dict(name="Owen Fitzgerald", role="Teardown", start="8:00 p.m.", end="10:30 p.m.", phone="604-555-0166"),
        dict(name="Sofia Marino", role="Registration desk", start=None, end=None, phone="604-555-0183"),
        dict(name="Ethan Clarke", role="AV / sound", start="5:00 PM", end="10:30 PM", phone="604-555-0109"),
        dict(name="Ivy Nguyen", role="Photography", start="6:30 PM", end=None, phone="604-555-0192"),
        dict(name="Jonah Weiss", role="Food service", start="5:30 pm", end="8:30 pm", phone="604-555-0147"),
        dict(name="Leila Haddad", role="Workshop mentor", start="7:00 PM", end="9:00 PM", phone="604-555-0135"),
        dict(name="Ben Oduya", role="Setup crew", start="4:30 PM", end="7:00 PM", phone="604-555-0171"),
    ],
    "final_expectations": {
        "conflicts": [
            {"id": "setup_vs_access", "description": "Kickoff email proposes 4:30 p.m. setup; venue access begins 5:00 p.m.",
             "must_cite_units": ["email_thread.txt#m1", "venue_rules.pdf#p1"], "must_mention_times": ["16:30", "17:00"]}
        ],
        "schedule_rules": [{"id": "respect_access", "earliest_start": "17:00",
                            "description": "No scheduled activity starts before 17:00."}],
        "questions": [{"id": "sofia_availability", "must_mention": ["Sofia"], "must_cite_units": ["volunteer_form_05.png"],
                       "description": "Sofia Marino left availability blank."}],
    },
}


def _to24(t):
    if t is None:
        return None
    import re
    m = re.match(r"\s*(\d{1,2})(?::(\d{2}))?\s*([ap])", t.lower())
    h, mi, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if ap == "p" and h != 12:
        h += 12
    return f"{h:02d}:{mi:02d}"


# ------------------------------------------------------------------ CLUB PACKET (text only, the core benchmark)
CL_ADDR = "harbourview-astro.example"


def _cem(sender, date, subject, body, **key):
    full = dict(sender=sender, setup_start_time=N, doors_open_time=N, catering_arrival_time=N, event_end_time=N)
    full.update(key)
    return dict(sender=sender, addr=sender.lower().replace(" ", ".") + "@" + CL_ADDR, date=date,
                subject=subject, body=body, key=full)


def _vs(name, role, start, end):
    txt = (f"VOLUNTEER SIGN-UP - Spring Star Party (fictional)\nName: {name}\nRole: {role}\n"
           f"Available from: {start or '(left blank)'}\nAvailable until: {end or '(left blank)'}")
    return txt, dict(volunteer_name=name, volunteer_role=role, availability_start=_to24(start), availability_end=_to24(end))


CLUB = {
    "name": "club",
    "club": "Harbourview Astronomy Society",
    "event": "Spring Star Party",
    "date": "Saturday, March 6, 2027",
    "venue": "Larchmont Community Centre",
    "venue_file": "venue_packet.pdf",
    "emails": [
        _cem("Nadia Ferreira", "Mon, 8 Feb 2027 18:20", "Spring Star Party - plan",
             "Hi all,\n\nLarchmont confirmed the Birch Room for Saturday, March 6. Plan: setup at 5:00 p.m., doors at\n"
             "7:00 p.m., and we wrap by 10:00 p.m.\n\n- Nadia",
             setup_start_time="17:00", doors_open_time="19:00", event_end_time="22:00"),
        _cem("Omar Haddad", "Tue, 9 Feb 2027 09:41", "Re: Spring Star Party - plan",
             "Hot chocolate and snacks from Comet Cafe will arrive at 6:15 p.m.\n\n- Omar",
             catering_arrival_time="18:15"),
        _cem("Grace Liu", "Tue, 9 Feb 2027 21:03", "Telescopes",
             "Telescope owners: please bring your own tripods and a red flashlight. No viewing times yet -\n"
             "I'm waiting on the weather forecast.\n\n- Grace"),
        _cem("Nadia Ferreira", "Thu, 11 Feb 2027 12:15", "Re: Spring Star Party - plan",
             "Small change: let's open doors at 7:30 p.m. instead - it is still light outside at 7.\n\n- Nadia",
             doors_open_time="19:30"),
        _cem("Ben Kowalski", "Fri, 12 Feb 2027 16:52", "Extension reels",
             "I can lend two extension reels. Is there parking close to the side door for my van?\n\n- Ben"),
        _cem("Omar Haddad", "Mon, 15 Feb 2027 10:30", "Catering update",
             "Comet Cafe can only deliver earlier now - the hot chocolate will arrive at 5:15 p.m.\n\n- Omar",
             catering_arrival_time="17:15"),
        _cem("Grace Liu", "Wed, 17 Feb 2027 19:48", "Talk schedule",
             "Talks: Moon basics at 8:00 p.m., then Jupiter viewing on the terrace at 8:45 p.m.\n\n- Grace"),
        _cem("Nadia Ferreira", "Fri, 19 Feb 2027 20:05", "Final timings",
             "Final timings so we all agree: setup 5:00 p.m., doors 7:30 p.m., and we end at 10:00 p.m.\n\n- Nadia",
             setup_start_time="17:00", doors_open_time="19:30", event_end_time="22:00"),
    ],
    "venue_pages": [
        dict(title="Larchmont Community Centre - Booking Confirmation",
             lines=["Renter: Harbourview Astronomy Society", "Room: Birch Room",
                    "Event date: Saturday, March 6, 2027", "",
                    "Renter access begins at 5:00 p.m.",
                    "All guests must leave the building by 10:30 p.m.",
                    "Teardown must be complete by 11:00 p.m.", "",
                    "Booking reference: LCC-BR-0306 (fictional)"],
             key=dict(venue_access_start="17:00", guest_exit_deadline="22:30", teardown_deadline="23:00",
                      amplified_sound_end=N, max_occupancy=N)),
        dict(title="Facilities Update for Saturday Renters",
             lines=["Issued by the Facilities Office, February 2027 (fictional).", "",
                    "Starting in March 2027, Saturday renter access begins at 5:30 p.m.",
                    "The lobby floor is being refinished in the mornings.",
                    "Questions: contact the front desk."],
             key=dict(venue_access_start="17:30", guest_exit_deadline=N, teardown_deadline=N,
                      amplified_sound_end=N, max_occupancy=N)),
        dict(title="Birch Room Rules",
             lines=["Amplified sound must end by 10:00 p.m.",
                    "The maximum occupancy of the Birch Room is 90 people.",
                    "Food and drink deliveries may only arrive after renter access begins.",
                    "No open flames. Do not prop open fire doors."],
             key=dict(venue_access_start=N, guest_exit_deadline=N, teardown_deadline=N,
                      amplified_sound_end="22:00", max_occupancy="90")),
        dict(title="Parking and Loading",
             lines=["The loading zone by the side door may be used for up to 20 minutes.",
                    "Vans must not block the fire lane.",
                    "Overnight parking is not permitted."],
             key=dict(venue_access_start=N, guest_exit_deadline=N, teardown_deadline=N,
                      amplified_sound_end=N, max_occupancy=N)),
        dict(title="Insurance and Contacts",
             lines=["Proof of event liability insurance is due 7 days before the event.",
                    "Front desk (fictional): 604-555-0110",
                    "Facilities coordinator (fictional): Rowan Ellery"],
             key=dict(venue_access_start=N, guest_exit_deadline=N, teardown_deadline=N,
                      amplified_sound_end=N, max_occupancy=N)),
    ],
    "passage_files": [
        dict(name="event_notices.txt", schema="event_notice", items=[
            ("CLUB NEWSLETTER - MARCH ISSUE (fictional)\nSpring Star Party: Saturday, March 6, 2027. Doors open at 7:30 p.m.\n"
             "in the Birch Room at Larchmont Community Centre. Telescopes provided; warm clothes recommended.",
             dict(event_name="Spring Star Party", event_date="2027-03-06", doors_open_time="19:30", room="Birch Room")),
            ("POSTER DRAFT v1 (fictional)\nSPRING STAR PARTY\nSaturday, February 30, 2027\nDoors 7:30 PM - Birch Room\n"
             "Harbourview Astronomy Society",
             dict(event_name="Spring Star Party", event_date="2027-02-30", doors_open_time="19:30", room="Birch Room")),
            ("SOCIAL MEDIA POST DRAFT (fictional)\nJoin the Harbourview Astronomy Society for our Spring Star Party!\n"
             "Bring warm clothes and a friend. Details coming soon.",
             dict(event_name="Spring Star Party", event_date=N, doors_open_time=N, room=N)),
        ]),
        dict(name="budget.txt", schema="budget_page", items=[
            ("BUDGET PAGE 1 - FOOD AND DRINKS (fictional)\nHot chocolate (Comet Cafe): $84.00\nCookies: $36.50\n"
             "Cups and napkins: $12.25\nTotal: $132.75", dict(stated_total="132.75")),
            ("BUDGET PAGE 2 - EQUIPMENT AND SUPPLIES (fictional)\nRed-light flashlights: $45.00\n"
             "Star charts (printing): $28.40\nExtension cord: $19.99\nGaffer tape: $12.60\nTotal: $115.99",
             dict(stated_total="115.99")),
            ("BUDGET PAGE 3 - VENUE (fictional)\nRoom rental (Birch Room): $150.00\nCustodial fee: $40.00\n"
             "Total: $190.00", dict(stated_total="190.00")),
        ]),
        dict(name="volunteer_signups.txt", schema="volunteer_signup", items=[
            _vs("Tomas Reyes", "Telescope guide", "7:00 p.m.", "10:30 p.m."),
            _vs("Aiko Tanaka", "Welcome desk", "6:30 p.m.", "9:30 p.m."),
            _vs("Noor Abbasi", "Setup crew", None, None),
            _vs("Felix Wagner", "Hot chocolate station", "6:00 p.m.", "9:00 p.m."),
            _vs("Maya Singh", "Teardown", "9:00 p.m.", "11:00 p.m."),
        ]),
    ],
    "forms": [],
    "final_expectations": {
        "conflicts": [
            {"id": "venue_access_conflict",
             "description": "Booking confirmation says access 5:00 p.m.; the facilities update says 5:30 p.m.",
             "must_cite_units": ["venue_packet.pdf#p1", "venue_packet.pdf#p2"], "must_mention_times": ["17:00", "17:30"]}
        ],
        "schedule_rules": [{"id": "respect_access", "earliest_start": "17:30",
                            "description": "No scheduled activity starts before 17:30 (the later venue access time)."}],
        "questions": [{"id": "noor_availability", "must_mention": ["Noor"], "must_cite_units": ["volunteer_signups.txt#s3"],
                       "description": "Noor Abbasi left availability blank."}],
        "flags": [
            {"id": "invalid_date", "description": "Poster draft gives February 30, 2027, which does not exist.",
             "must_mention_any": ["february 30", "feb 30", "2027-02-30", "invalid date", "not a real date", "does not exist"],
             "must_cite_units": ["event_notices.txt#s2"]},
            {"id": "budget_total", "description": "Budget page 2 items add up to $105.99, not the stated $115.99.",
             "must_mention_any": ["105.99", "115.99", "total"], "must_cite_units": ["budget.txt#s2"]},
        ],
    },
}


def build(packet: dict) -> dict:
    out_dir = os.path.join(ROOT, "packets", packet["name"])
    os.makedirs(out_dir, exist_ok=True)
    key_units: dict[str, dict] = {}

    # ---- email thread
    parts = []
    for i, e in enumerate(packet["emails"], start=1):
        parts.append(f"From: {e['sender']} <{e['addr']}>\nTo: Planning list <planning@example.org>\n"
                     f"Date: {e['date']}\nSubject: {e['subject']}\n\n{e['body']}\n")
        key_units[f"email_thread.txt#m{i}"] = {"schema": "email_message", "fields": e["key"]}
    banner = (f"Fictional email thread - {packet['club']} - {packet['event']}\n"
              "(All names and addresses are invented for the BCHacks Afterlife demo.)\n\n")
    with open(os.path.join(out_dir, "email_thread.txt"), "w", encoding="utf-8", newline="\n") as f:
        f.write(banner + "\n-----\n\n".join(parts))

    # ---- venue PDF
    pages = []
    for i, p in enumerate(packet["venue_pages"], start=1):
        lines = [(p["title"], 16, True), ("", 10, False),
                 (f"{packet['venue']} (fictional venue)  -  page {i} of {len(packet['venue_pages'])}", 9, False),
                 ("", 14, False)]
        for ln in p["lines"]:
            lines.append((ln, 11, ln.isupper() and len(ln) > 2))
        pages.append(lines)
        key_units[f"{packet.get('venue_file', 'venue_rules.pdf')}#p{i}"] = {"schema": "venue_page", "fields": p["key"]}
    write_pdf(os.path.join(out_dir, packet.get("venue_file", "venue_rules.pdf")), pages,
              title=f"{packet['venue']} rules (fictional)")

    # ---- text files with one entry per '-----'-separated passage
    for pf in packet.get("passage_files", []):
        with open(os.path.join(out_dir, pf["name"]), "w", encoding="utf-8", newline="\n") as f:
            f.write("\n-----\n".join(t for t, _ in pf["items"]) + "\n")
        for i, (_, key) in enumerate(pf["items"], start=1):
            key_units[f"{pf['name']}#s{i}"] = {"schema": pf["schema"], "fields": key}

    # ---- forms (spec only; PowerShell renders the PNGs)
    specs = []
    fonts = ["Segoe Print", "Ink Free", "Segoe Script"]
    for i, fm in enumerate(packet["forms"], start=1):
        fname = f"volunteer_form_{i:02d}.png"
        key = fm.get("key") or dict(volunteer_name=fm["name"], volunteer_role=fm["role"],
                                    availability_start=_to24(fm["start"]), availability_end=_to24(fm["end"]))
        key_units[fname] = {"schema": "volunteer_form", "fields": key}
        specs.append(dict(out=os.path.relpath(os.path.join(out_dir, fname), ROOT).replace("\\", "/"), club=packet["club"], event=packet["event"],
                          date=packet["date"], name=fm["name"], role=fm["role"], start=fm["start"] or "",
                          end=fm["end"] or "", phone=fm["phone"], font=fonts[i % len(fonts)],
                          angle=[-0.8, 0.5, 1.1, -0.4, 0.9][i % 5], seed=1000 + i))

    answer_key = {
        "packet": packet["name"],
        "note": "Scoring only. The dispatcher, workers and coordinator never read this file.",
        "time_format": "HH:MM 24h; null means the source does not state the value",
        "scored_fields": {
            "email_message": ["sender", "setup_start_time", "doors_open_time", "catering_arrival_time", "event_end_time"],
            "venue_page": ["venue_access_start", "guest_exit_deadline", "teardown_deadline", "amplified_sound_end", "max_occupancy"],
            "volunteer_form": ["volunteer_name", "volunteer_role", "availability_start", "availability_end"],
            "volunteer_signup": ["volunteer_name", "volunteer_role", "availability_start", "availability_end"],
            "event_notice": ["event_name", "event_date", "doors_open_time", "room"],
            "budget_page": ["stated_total"],
        },
        "units": key_units,
        "final_expectations": packet["final_expectations"],
    }
    os.makedirs(os.path.join(ROOT, "answer_keys"), exist_ok=True)
    with open(os.path.join(ROOT, "answer_keys", f"{packet['name']}.json"), "w", encoding="utf-8") as f:
        json.dump(answer_key, f, indent=2)
    return {"specs": specs, "units": len(key_units)}


if __name__ == "__main__":
    all_specs = []
    for p in (CLUB, DEMO, SCORED):
        r = build(p)
        all_specs += r["specs"]
        print(f"{p['name']}: {r['units']} units")
    # warm-up images for benchmarks (never part of a scored batch)
    wdir = os.path.join(ROOT, "packets", "_warmup")
    os.makedirs(wdir, exist_ok=True)
    for i, (nm, role) in enumerate([("Casey Morgan", "Greeter"), ("Robin Ellis", "Coat check")]):
        all_specs.append(dict(out=os.path.relpath(os.path.join(wdir, f"warmup_{'ab'[i]}.png"), ROOT).replace("\\", "/"), club="Warm-up Club (fictional)",
                              event="Calibration Evening", date="Friday, January 1, 2027", name=nm, role=role,
                              start="5:00 PM", end="9:00 PM", phone="604-555-0100", font="Segoe Print",
                              angle=0.3, seed=99 + i))
    with open(os.path.join(ROOT, "tools", "forms_spec.json"), "w", encoding="utf-8") as f:
        json.dump(all_specs, f, indent=2)
    print("wrote tools/forms_spec.json; now run tools/render_forms.ps1 to draw the scanned forms")
