# Glance Glow: design

Status: design, December 2026. Built as v0.1 (see the [build plan](v0.1-plan.md)); the "Later" items are not.

## What it's for

A house has plenty of small things that need doing at the right moment: putting a bin out the
evening before collection, emptying the washing machine, unloading the dishwasher, watering the
plants. Home Assistant knows about most of them, but the knowledge usually ends up in a phone
notification, or in one automation per appliance that turns some lamp a colour and never turns it
back.

Glance Glow makes each of these an **alert**: one object that knows what makes it true, what state
it is in, how each state looks on a light, when it clears, and what a button press means. The
lights can be anything Home Assistant can colour; it was designed around a strip of addressable
LEDs (an ESPHome `partition` light per LED) where each LED sits inside a small printed model of the
thing it's about, some with a push button.

## Alerts

### Sources

What makes an alert true, read from Home Assistant state:

1. **Entity state**: an entity's states mapped to alert states. An appliance's operation state:
   delayed start → *scheduled*, running → *running*, finished → *needs you*. A binary sensor or
   input boolean is the simple case (on → *needs you*).
2. **Latch**: set by one thing, cleared by another, remembered across restarts. A washing machine:
   set when the programme finishes, cleared when the door opens or the machine is switched off.
   This replaces the usual "input boolean plus an automation" pair.
3. **Calendar**: an event whose title matches a pattern, shown from a lead time and cleared by a
   time or a press. A waste collection calendar: tomorrow's event, shown from the evening before,
   one colour per kind of waste.

### States

A small fixed set, so every alert in the home reads the same way:

| State | Meaning |
|---|---|
| *off* | nothing to say |
| *scheduled* | something will happen on its own; no action needed |
| *running* | it's happening now |
| *heads up* | soon (the bins go out tonight, the plants are due today) |
| *needs you* | act now |

Each alert uses the states it needs.

### Looks

Per state: colour, brightness, an effect (a slow pulse for *needs you*), and an optional flash when
the state starts.

### Clearing

An alert clears when its source goes false, when it's **acknowledged** (its button, its HA button
entity or an action call), after a **timeout**, or **at a time** (collection day, mid-morning).

### Buttons and press actions

A physical button belongs to an alert, because what a press means depends on the alert's state.
A dishwasher model's button: when idle, run a "start in the cheapest window" script; when
scheduled, run it again to re-plan; when finished, acknowledge. A plants model's button: "I just
watered them", which presses the plant-care reminder's own *done* button, so the source clears.
A long press snoozes (one hour by default).

Buttons arrive as Home Assistant event entities (`press`, `long_press`). Every alert also has an
HA button entity and there is a `glance_glow.press` action, so a dashboard, a phone or a voice
assistant can do what the physical button does.

### Modes

Per alert, as in the author's other integrations: *off*, *log only* (state changes and presses are
logged with what they would have done; no light or action is touched) and *live*. New alerts start
in log only, so one can run beside the automation it replaces before taking over.

### Building blocks

Everything above is built from **blocks**, so behaviour is added or removed per alert by adding or
removing a block, and a new kind of behaviour is one new block:

| Stage | What a block does | First blocks |
|---|---|---|
| Input | proposes a state (several inputs: the most urgent wins) | Entity state, Latch, Calendar |
| Modifier | lowers, hides or holds the state | Only when, Acknowledge, Snooze, Timeout, Night |
| Reaction | a gesture in a state → something to do | Acknowledge, Snooze, Run an action |
| Output | shows the final state somewhere | Light (later: Room Routines light, phone notification) |

The five states and the look per state are fixed: a shared vocabulary is what lets any block
combine with any other.

**Conditions are Home Assistant's own**: wherever a block needs a condition it takes an HA
condition (state, attribute, numeric, time, sun, zone, template, and/or/not), edited with HA's
condition editor, so anything Home Assistant knows can take part. Inputs and *Only when* are the
"if this, and this"; outputs and reactions are the "then that". An entity that is unavailable
gives "don't know", which never counts as a change.

Each block declares its settings as a schema of HA selectors, so the page draws its editor with no
code per block. **Starting points** (Appliance finished, Appliance status, Calendar day, Chore
due) are ready-made stacks to begin from.

## Outputs, and who owns a light

- **Lights that belong to no room routine** (the indicator LEDs): Glance Glow drives them directly
  and owns them. If two alerts want the same light, the first in the list wins. When a light comes
  back after being unavailable (a power cut, a reflash), its current look is sent again.
- **Lights a [Room Routines](https://github.com/olig89/room-routines) room controls**: Glance Glow
  never writes to them. It hands them to Room Routines, which holds them as it holds its own
  *Inform* lights: on top of everything else in the room, shown with the room off, and given back
  to the room's routine (or to how they were) when the alert ends. No light ever has two writers.
  Without Room Routines installed, every light is written directly.

**Night**: a quiet window (a time range, or an on/off entity) in which every indicator light dims
to a low level; *needs you* still shows, dimmed.

### The link with Room Routines

Room Routines gets a small public API for holds that come from elsewhere, built on its existing
Inform layer:

- `room_routines.inform_start`: a source id, the lights, a look per light, flash, effect;
- `room_routines.inform_end`: the source id.

An external hold behaves like one of the room's own Informs, survives a restart, and is drawn on
the Timeline. The room's own Informs keep priority unless the room's page orders them otherwise.
Glance Glow calls these on every state change for the lights of an alert that belong to a room.

Status lights that have no lifecycle (a "muted" light during a call) stay Room Routines Informs.
The test for what belongs here: *does it need to be acknowledged, remembered or acted on?*

## Entities and actions

Per alert:

- `sensor.<alert>`: an enum of its state; attributes: colour, since, reason;
- `button.<alert>_acknowledge`: acknowledge;
- `select.<alert>_mode`: off / log only / live (kept in runtime state; changing it never reloads).

Actions: `glance_glow.press` (alert, gesture), `glance_glow.acknowledge`, `glance_glow.snooze`.

## How it's built

As the author's other integrations:

- one config entry (`single_config_entry`), `integration_type: service`,
  `iot_class: calculated`;
- a pure-Python core (sources, the state machine, who owns which light) with no Home Assistant
  imports, unit-tested; a thin Home Assistant layer around it;
- configuration in the entry's options, edited on a **sidebar page** over websocket commands:
  the shelf of alerts in their current colours, an editor per alert, **Test** (show a state's look
  on the real light for ten seconds) and recent history;
- runtime state (latches, acknowledged, snoozed, since) in a `Store`, so a restart remembers that
  the washing is still waiting;
- logbook entries for every state change, press and action;
- the version in `manifest.json`, `const.py` and the page, checked by a test.

## First version

Four alerts on a strip of indicator LEDs:

| Alert | Source | States | Button |
|---|---|---|---|
| Bins | Calendar: tomorrow's collection, by kind | *heads up* from the evening before, one colour per kind; two kinds on one day alternate | Optional "taken out"; otherwise clears at a time on collection day |
| Dishwasher | Operation state | *scheduled*, *running*, *needs you* until the door opens | Later: start in the cheapest window / re-plan / acknowledge |
| Washing machine | Latch: finished → door opened or switched off | *needs you* | None |
| Plants | A plant-care reminder's *overdue* sensor; *due today* from its days-until-due | *heads up*, *needs you* | "I just watered them" |

Plus: modes, acknowledge entities and actions, night dimming, and the sidebar page.

## Later

- The Room Routines link (needs a Room Routines release).
- Phone notifications as an output per state, so an alert's light and its notification are one
  thing, and acknowledging either clears both.
- More sources: a number past a threshold (soil moisture, a water level, CO₂), "unavailable for N
  minutes" (device health), an energy-price state ("cheap now").
- Show *needs you* only when someone is home, or in the room.
- More buttons per strip.
