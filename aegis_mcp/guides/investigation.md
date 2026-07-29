# Investigating an AEGIS incident

A playbook for working out what actually happened, in the order that wastes the
least of the user's attention.

## The rule

**Look before you conclude.** Every tool that returns an image exists so that
you form your view from the footage rather than from the detector's label. The
detector says "unknown person". Only the frames say whether that is a courier,
a neighbour, or someone trying a door handle.

## Order of operations

1. **`get_incident`** — kind, severity, mode, camera, person, clip. Severity is
   already mode-aware: `unknown_person` is `medium` in Home and `high` in
   Sleep. Do not re-derive it; confirm or downgrade it from evidence.

2. **`get_incident_evidence`** — the saved captures plus frames from the clip
   recorded at the moment it fired. Usually enough to resolve the whole thing.

3. **`get_clip_frames`** — if the evidence is ambiguous. Start with `count=12`
   across the whole clip (`start=0, end=1`) to find roughly when the interesting
   thing happens, then re-call with a narrow window and a higher count.

4. **`get_camera_snapshot`** — is it still happening *now*? An incident from
   four minutes ago and an empty driveway is a different situation to the same
   incident with someone still standing there.

5. **`get_scene`** and **`get_room_counts`** — where is everyone, right now.
   Cameras only see where they point; WiFi sensing covers the rest of the
   house, in the dark, through walls. If cameras show nobody but WiFi shows one
   person in the back bedroom, that is the single most important fact available.

## Building the picture

- **`get_person_dossier`** — the difference between "a stranger" and "the same
  stranger who has now come three nights running". Check `visit_count`,
  `typical hours`, and `associates`.
- **`analyze_appearance`** — clothing colours, height, whether the face was
  covered and how. `face_covered` with high confidence is the strongest
  behavioural signal available; a person who conceals their face on someone
  else's property has made a decision.
- **`extract_faces`** — pulls face crops out of a clip. Use when someone is
  visible but unidentified.
- **`detect_license_plates`** — for a vehicle. Always quote the confidence.
- **`get_name_suggestions`** — if audio is enabled, someone may have said a
  name while they were on camera.

## Deciding

Ask three questions:

1. **Is this a person, and are they unrecognised?** Pets, shadows, headlights
   and rain all trigger motion. Look.
2. **Should they be there, in this mode, at this hour?** A delivery at 11am in
   Home mode is nothing. The same person at the same door at 3am in Sleep mode
   is not.
3. **Is anything about it deliberate?** A covered face, a tried handle, a second
   pass by the same vehicle, someone moving between cameras away from the
   lights.

## Reporting

`notify_user` — one line, concrete, decision-shaped:

> Unrecognised man, dark hood, tried the back door at 03:12 and is still in the
> side passage. Nobody else is home.

Not: *"Alert: incident detected on camera 2."*

Use `urgency="critical"` only for someone unrecognised inside the house, a
covered face at an entry point, a weapon, forced entry, or a fall. Everything
else respects the user's quiet hours, which is correct.

Then `add_incident_note` with your reasoning and what you could not determine,
and close it with `resolve_incident` or `dismiss_incident`. The note is what the
user reads over breakfast; write it for them.

## What not to do

- Do not report a WiFi position as a fact. It is an estimate; say so.
- Do not report a plate below ~0.7 confidence without flagging it as uncertain.
- Do not `rename_person` on a guess. A wrong name poisons every future match.
- Do not wake someone twice for the same event — AEGIS already deduplicates
  repeat detections into one incident.
- Do not claim you reviewed footage you did not fetch.
