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


A Home Assistant integration (in design, nothing to install yet): small lights around the home
that show, at a glance, what needs doing. The bins go out tomorrow, the washing is done, the
dishwasher is scheduled, the plants want water. Each alert has a state, a colour per state, a
rule for when it clears, and optionally a button that does something about it.

Status: **design**. See [docs/design.md](docs/design.md) and the [v0.1 build plan](docs/v0.1-plan.md).

Part of a family of integrations by the same author:
[Room Routines](https://github.com/olig89/room-routines),
[Watt Window](https://github.com/olig89/watt-window),
[Heat Habits](https://github.com/olig89/heat-habits),
[Away Assistant](https://github.com/olig89/away-assistant),
[Button Blueprinter](https://github.com/olig89/button-blueprinter),
[Scene Setter](https://github.com/olig89/scene-setter).

## Presses and who can make them

An alert's physical button, its acknowledge button entity and the `glance_glow.press`,
`glance_glow.acknowledge` and `glance_glow.snooze` actions all do the same thing. So anyone
allowed to press an alert's button entity or call `glance_glow.press` (any user, a dashboard, a
voice assistant, an automation) runs the action configured for that press.

## License

MIT
