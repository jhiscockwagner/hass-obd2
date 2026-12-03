# OBDb: repositories, signals and updates

## Repository selection

* The list of repositories comes from the GitHub API (`/orgs/OBDb/repos`, all pages). It is cached for 24 hours, revalidated with its `ETag`, and a stale copy is used if GitHub is down. An optional GitHub token (options flow) raises the unauthenticated limit of 60 requests an hour; a 429, or a 403 with an exhausted quota, is reported with the reset time. Nothing about vehicles is hardcoded.
* Matching normalizes names to lowercase letters and digits and compares the NHTSA make and model with the repository name `Make-Model-Words`: an exact match; the NHTSA *series*; a repository whose model is a prefix of the NHTSA model (`Silverado 2500HD` → `Chevrolet-Silverado`); a repository that extends the model (`Mustang` → `Ford-Mustang-Mach-E`); then similar spellings. A small alias table handles `VW`, `Chevy`, `Mercedes` and `Alfa`.
* Only an exact match or one unambiguous prefix match becomes the **proposal**. Everything else is listed as a candidate. You always see the proposal and can override it or search by name. A repository that exists but has no signals (an empty template) is reported, not accepted.

## Which signal set applies

Repositories hold `signalsets/v3/default.json` and rarely (about 1 in 80) year files named `YYYY.json` or `YYYY-YYYY.json`. The integration loads:

1. the year files whose range contains the model year, narrowest first;
2. `default.json`;
3. the standard OBD-II PIDs from the `SAEJ1979` repository (vehicle repositories do not contain them).

For a command that appears in several layers, the highest layer wins; rows of the same command within one layer are merged into one request. Each command's `filter` is applied to the model year with `from`, `to` and `years`; `from` greater than `to` is the inverted form (up to `to`, or from `from`, which excludes the years in between); `from` equal to `to` is a single year. **`dbgfilter` and `dbg` are debug metadata and never exclude a production signal.** `generations.yaml` is not used for filtering.

The parser (`obdb/parser.py`) keeps every original field, including unknown ones, and drops only the command or signal that is malformed, with a note in the diagnostics. See [entities.md](entities.md) for how fields map to entities.

## Signal selection

Signals are grouped by the top level of their OBDb `path` (Engine, Battery, Tires, …). Each entry shows name, unit, the ECU type (or request header), the suggested metric and a *hidden* flag. Choose by category, search (all words must appear in the ID, name, path or description), add the suggested metrics, select everything shown or clear. Signals OBDb marks `hidden` are not offered until you enable *Advanced*. Synthetic signals (`ratio`, `select`, `unit`) are offered when the signals they depend on exist, and their dependencies are requested automatically.

The selection is stored in the config entry options, so you can change it later without the VIN.

## Updating signal definitions

* Files are cached for 24 hours and revalidated with their `ETag` (a 304 costs no download), so OBDb fixes arrive automatically after a restart or reload.
* To pull them now, call the action **`hass_obd2.refresh_definitions`** (administrators only): it re-downloads every vehicle's files and reloads the entries.
* The decoding is entirely in Home Assistant, so a corrected decoding rule or unit takes effect without reflashing. Changes to which commands exist or how often they are polled need the firmware to be **regenerated and reinstalled**: use *Options → Regenerate firmware*.
* Signals that disappear from OBDb are ignored (their entities stay in the registry and show unavailable until you delete them).
