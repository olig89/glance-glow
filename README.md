<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/olig89/glance-glow/main/custom_components/glance_glow/brand/dark_logo.png">
    <img alt="Glance Glow" src="https://raw.githubusercontent.com/olig89/glance-glow/main/custom_components/glance_glow/brand/logo.png" height="72">
  </picture>
</p>

<p align="center">
  <a href="https://my.home-assistant.io/redirect/marketplace_repository/?owner=olig89&repository=glance-glow&category=integration"><img alt="Home Assistant Marketplace, custom repository" src="https://img.shields.io/badge/HA%20Marketplace-custom-41BDF5"></a>
  <a href="https://github.com/olig89/glance-glow/releases"><img alt="Latest release" src="https://img.shields.io/github/v/release/olig89/glance-glow?color=6F7F2A"></a>
  <img alt="Home Assistant 2026.9 or later" src="https://img.shields.io/badge/Home%20Assistant-2026.9%2B-18BCF2">
  <a href="https://github.com/olig89/glance-glow/actions/workflows/tests.yml"><img alt="Tests" src="https://github.com/olig89/glance-glow/actions/workflows/tests.yml/badge.svg"></a>
</p>


Small lights around the home that show, at a glance, what needs doing: the bins go out tomorrow,
the washing is done, the dishwasher is scheduled, the plants want water. Each thing is an
**alert** with a state, a look per state, a rule for when it clears, and optionally a button that
does something about it.

## What it does

- **Five states, the same everywhere:** *Off* (nothing to say), *Scheduled* (it will happen on its
  own), *Running* (it's happening), *Heads up* (soon) and *Needs you* (act now). Each alert uses the
  ones it needs, with a look per state: colour, brightness, an effect, and how it draws the eye
  when it starts (see [Attention](#attention-flash-or-brighten)).
- **Lights it owns:** an alert shows on the lights in its Light block, such as an indicator LED
  strip (one ESPHome light per LED) or a spare bulb. When two alerts want one light, the first in
  the list wins; a light no live alert wants is turned off; a light that comes back after a power
  cut gets its look again.
- **Room lights, through Room Routines:** an alert can also show on lights a
  [Room Routines](https://github.com/olig89/room-routines) room controls (a shelf strip, a hallway
  light). Room Routines holds them like its own Informs and hands them back when the alert ends
  (see [Room Routines](#room-routines)).
- **Night:** a quiet window (a time range or any condition) dims every look; it can hide some
  states until morning.
- **Presses:** a physical button (an event entity), the alert's Acknowledge button entity and the
  `glance_glow.press`, `glance_glow.acknowledge` and `glance_glow.snooze` actions. What a press
  does depends on the state the alert is in.
- **Modes per alert:** *Off*, *Log only* (works out its state and writes it in the logbook, but
  touches no light and runs no action) and *Live*. New alerts start in Log only, so one can run
  beside the automation it replaces until you trust it.
- **Entities per alert:** a state sensor (with the reason, since when and any holds), an
  Acknowledge button and a mode select. Every state change, press and action is in the logbook.
- **A sidebar page:** the shelf of alerts in their current colours, an editor per alert with
  **Test** (a state's look on the real light for ten seconds), and recent history.

It is built to survive restarts: latches, acknowledgements, snoozes and what each light shows are
stored; the first evaluation after a restart waits until Home Assistant has started, never
flashes and never counts as a press.

## Blocks

An alert is a stack of **blocks**. Add or remove a block to add or remove behaviour; the page
draws every block's settings from the block itself.

| Stage | What a block here does | Blocks |
|---|---|---|
| Input | proposes a state; the most urgent proposal wins (equal ones: the first in the list) | Entity state, Latch, Calendar |
| Modifier | hides, holds or changes what the inputs propose | Only when, Acknowledge, Snooze, Timeout, Night |
| Reaction | a press in a state does something; the first reaction that handles it wins | Acknowledge, Snooze, Run an action |
| Output | shows the final state somewhere | Light, Room Routines light |

The catalogue:

- **Entity state:** shows a state while Home Assistant conditions are true.
- **Latch:** set when one thing becomes true, cleared when another does (or by acknowledging);
  remembered across restarts. The washing is done until the door opens.
- **Calendar:** shows a calendar event ahead of its day (the bins the evening before), one look per
  kind of event; two kinds on one day alternate.
- **Only when:** shows the alert only while conditions are true (someone is home).
- **Acknowledge:** a press says "seen it": the alert stops showing this occurrence, for as long as
  the occurrence lasts. The Acknowledge button and action always work.
- **Snooze:** a long press hides the alert for a while (an hour by default); it comes back unless
  it changed.
- **Timeout:** hides a state after it has shown for a while, until it happens again.
- **Night:** dims every look at night. Set once for the house; an alert's own Night overrides it,
  or says "never dim".
- **Run an action:** a press in a state runs Home Assistant actions (a script, a button press).
- **Light:** shows the alert on lights Glance Glow owns; each light's resting level and attention
  are house settings (see below).
- **Room Routines light:** shows the alert on room lights through Room Routines (0.18.1 or later);
  see [Room Routines](#room-routines).

### If this, and this, then that

Wherever a block needs a condition, it takes **Home Assistant's own conditions** (state, attribute,
numeric, time, sun, zone, template, and/or/not), edited with Home Assistant's condition editor. So
anything Home Assistant knows can take part. Inputs and *Only when* are the "if this, and this";
outputs and reactions are the "then that". An entity that is unavailable gives "don't know", which
never counts as a change: an alert holds what it showed rather than flicker.

### Starting points

A new alert starts blank or from a ready-made stack you then edit:

- **Appliance finished:** Latch, Acknowledge and a Light: *needs you* (a green pulse) when a
  programme finishes, until the door opens or the machine is switched off.
- **Appliance finished on a room light:** the same, shown on a room's light through Room
  Routines.
- **Appliance status:** three Entity state blocks for scheduled, running and finished, and a Light.
- **Calendar day:** Calendar, Acknowledge and a Light: *heads up* from the evening before, one
  colour per kind of collection; clears mid-morning or when acknowledged.
- **Chore due:** *heads up* on the day a chore is due, *needs you* once overdue; a press runs the
  chore's own "done" (so the reminder clears at its source), a long press acknowledges.

## Install

[Open Glance Glow in your Home Assistant Marketplace](https://my.home-assistant.io/redirect/marketplace_repository/?owner=olig89&repository=glance-glow&category=integration) → download → restart Home Assistant.
Before Home Assistant 2026.11, add `https://github.com/olig89/glance-glow` in HACS → three dots →
Custom repositories (Integration) instead, then download it there.

## Set up

1. Settings → Devices & services → Add integration → **Glance Glow** (no questions).
2. Open **Glance Glow** in the sidebar and add an alert, blank or from a starting point.
3. Fill in its blocks (the conditions, the lights), its looks per state, and use **Test** to see
   each look on the light.
4. Leave it in **Log only** for a few days and compare the logbook with what really happened.
   Then switch it to **Live**.

The house settings (a Night for every alert, the default snooze length, each light's own
settings) and the order of the alerts (the first wins a shared light) are on the same page.

## Attention: flash or brighten

Each look says what happens on the light when its state starts (*Attention when it starts*):

- **None:** the look just shows.
- **Flash:** a short flash, then the look.
- **Brighten:** the light goes to its brighten level (full brightness by default) for a few
  seconds, then settles to the look. Gentler than a flash, and easy to see from across a room.
- **Default:** whatever the light itself is set to (House, Lights).

It plays once per occurrence: not again on the next evaluation, not when Night dims the light, not
after a snooze ends and never after a restart. When a calendar day shows two looks, the first look
that has an attention decides, and the two looks start alternating once it has settled. A **Test**
plays it once too.

## The house's lights

House → **Lights** lists every light an alert's Light block uses, with that light's own settings:

- **Resting level** (1-100 %): scales every look's brightness on this light, so a bright bulb can
  sit next to small LEDs. Night's cap applies after it.
- **Attention:** what a look's *Default* does here (none, flash or brighten).
- **Brighten for** (1-30 s, default 3) and **Brighten to** (default 100 %). At night a brighten
  goes to at most twice the night brightness, and never below the look itself.
- **Try** plays the saved attention once on the light.

A light with no settings rests at 100 % and has no attention, so nothing changes until you choose.
Settings for a light no alert uses any more (or one removed from Home Assistant) are kept and
marked; forget them from the list.

A press on a button gives feedback on the alert's lights in the light's own style: a brighten for
a brighten light, a flash otherwise (a press always confirms). A light showing nothing gets a dim
white look for it, dimmed further at night.

### From 0.1: the brightness scale

0.1 had a *Brightness scale* on each Light block. From 0.2 it is each light's **resting level**:
when 0.2 first loads, every light without settings takes the scale of the first Light block that
names it with a scale other than 100 % (in alert order, then block order). The list shows them, and
the next save stores them. If two blocks gave one light different scales, the first wins on both
and the log says so. Nothing else looks different.

**Going back to 0.1:** 0.2 still writes what 0.1 reads (each look's flash, each block's scale), so
0.1 shows your alerts as 0.1 did: its own scales, flashes where a look says Flash, and nothing for
Brighten or Default. But **saving anything in 0.1 drops the house's light settings**: back on 0.2,
resting levels come back from the kept scales, while other resting levels, attentions and brighten
settings must be set again.

## Presses, and who can press

A physical button belongs to an alert: add its event entity as the alert's button. A press and a
long press are the gestures; common raw event types count too (`short_release` or `initial_press`
as a press, `long_release` or `repeat` as a long press), only one per press.

What a press does is decided with the alert's state at that moment: the first reaction block that
handles that gesture in that state wins (acknowledge when it needs you, run "start the programme"
when it is off). In Log only, the logbook says what a press would have done.

**Who can press:** the button entity and the actions do exactly what the physical button does. So
anyone allowed to press an alert's button entity or call `glance_glow.press` (any user, a
dashboard, a voice assistant, an automation) runs the action configured for that press. A saved
action runs with no user context (not as the person pressing), so a non-admin can start it by
pressing. Only admins can see and change alerts on the page; other users see the shelf.

## Room Routines

Glance Glow never writes to a light that a [Room Routines](https://github.com/olig89/room-routines)
room controls: no light ever has two writers. To show an alert on room lights, use the **Room
Routines light** block (needs **Room Routines 0.18.1 or later**). Glance Glow asks; Room Routines
holds the lights like one of its own *Inform* lights:

- **In any room mode** (off and log only included), on top of everything else in the room: a
  routine, motion or a blend never overwrites them.
- **Handed back when the alert shows nothing** (off, acknowledged, snoozed, hidden by Night, log
  only, deleted): the light goes back to what the room is doing, or to how it was. Glance Glow
  never switches a room light off.
- **One hold per alert**, shown on Room Routines' page, Timeline and logbook under the alert's
  name. Among Glance Glow's alerts the first in the list wins a light (as for the Light block);
  among Room Routines' own Informs and other integrations, Room Routines decides (its own Informs
  first, unless a room ranks holds higher). A Test takes the alert's lights for ten seconds, then
  they go back to whatever showed before.
- **Brightness** follows the light's resting level (House, Lights) and Night, as on any light.

Limits:

- **One look per light:** a hold has one look per light, so an alert showing two looks (two
  calendar kinds on one day) shows the first; alternating looks are a Light-block feature.
- **Attention:** *flash* is Room Routines' single flash when the hold starts or changes (not the
  Light block's flash and back); *brighten* shows the bright look, then the resting look. Neither
  plays after a restart.
- **Effects:** sent only when every light of the alert's hold offers the effect.
- **No press feedback** on room lights: only Room Routines writes them.

Checks, so nothing is written twice:

- **Saving** refuses a Light block with a room's light (power circuits included), and a Room
  Routines light block with a light no room can hold. The block's light picker offers only the
  lights Room Routines can hold; without Room Routines 0.18.1 it offers none and says so.
- **At run time** a Light block never sends to a room's light (a light added to a room after
  saving), with a repair issue; a Room Routines light block leaves out a light Room Routines can't
  hold, with a repair issue per alert.
- **Without Room Routines 0.18.1** (missing, older, or not loaded) the block sends nothing, the
  alert's state doesn't change, and a repair issue per alert says what's needed. It shows again
  once Room Routines is back.

Holds survive restarts of either integration. Removing or disabling Glance Glow ends all its holds;
if Room Routines isn't running then, end them on Room Routines' page (each room's card has an
**End** button for holds).

## Good to know

- **A latch misses what happened entirely during a restart:** a washing machine that finished
  while Home Assistant was restarting is caught up, but a door opened and shut while it was down
  is not seen.
- **Block titles and settings are in English** on the page (Home Assistant's own editors and the
  entities are translated as usual).
- **Flash and effects depend on the light:** an effect is sent only to a light that lists it, and a
  light without a flash feature gets a quick off-on instead. A brighten works on any dimmable light.
- Actions hold fixed values: templates in actions aren't supported yet.
- **Off forgets what the inputs remember** (a latch, a held calendar day); acknowledgements are
  kept.

## Requirements

- Home Assistant 2026.9 or later.
- The logbook and recorder for the page's history.
- Lights Home Assistant can colour.
- For room lights: [Room Routines](https://github.com/olig89/room-routines) 0.18.1 or later.

## Design

See [docs/design.md](docs/design.md) and the build plans ([v0.1](docs/v0.1-plan.md), [v0.2 and v0.3](docs/v0.2-plan.md)). Adding a block:
[CONTRIBUTING.md](CONTRIBUTING.md).

## Development

Decisions live in `custom_components/glance_glow/core/` with no Home Assistant imports and are
unit-tested; the Home Assistant layer runs them. `pip install -r requirements_test.txt && pytest`.

## More integrations

Part of a small family of Home Assistant integrations, built the same way and made to work together: see them all at [olivergill.com/home-assistant](https://olivergill.com/home-assistant/).

## License

MIT
