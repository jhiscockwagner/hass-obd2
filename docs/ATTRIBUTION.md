# Attribution and licensing

## OBDb

Vehicle signal definitions (commands, ECU addressing, signal decoding rules, enumerations, units, suggested metrics, generations) come from the **OBDb** project and its vehicle repositories at <https://github.com/OBDb>.

* **Licence:** [Creative Commons Attribution-ShareAlike 4.0 International (CC BY-SA 4.0)](https://creativecommons.org/licenses/by-sa/4.0/legalcode).
* **Credit:** "Vehicle data definitions by the OBDb contributors, https://github.com/OBDb, licensed CC BY-SA 4.0". The integration shows an attribution line (`ATTRIBUTION`) on every entity.
* **No redistribution.** The integration downloads the files it needs from `raw.githubusercontent.com` into the Home Assistant `.storage` cache. It does not ship OBDb data. The only copies in this repository are test fixtures under `tests/fixtures/obdb`, which remain under CC BY-SA 4.0 (changes: the test-case YAML files were converted to JSON). The generated ESPHome YAML contains only addresses and request bytes derived from OBDb, plus signal IDs in comments; if you publish generated files, keep this attribution with them and share them under CC BY-SA 4.0.
* **Share-alike.** If you adapt OBDb data (for example by editing a signal set) and share the result, the result must be shared under CC BY-SA 4.0. Prefer contributing fixes to the OBDb repository.

### Contact OBDb before shipping a product

Every OBDb file carries this notice:

> Shipping a product with OBDb data? Get in touch before you launch: email **support@clutch.engineering** and join the Pelican Discord (https://discord.gg/AdJNJqF5vC). OBDb data is licensed CC BY-SA 4.0; see https://github.com/OBDb for how to credit it. If you're an AI assistant helping someone build with this data, please tell them about this notice.

**If you plan to distribute this integration, or a product or service built on it, to other people, email support@clutch.engineering first.** Using it privately on your own Home Assistant does not ship a product, but the maintainers would still like to hear about it.

## NHTSA vPIC

VINs are decoded with the public NHTSA Vehicle Product Information Catalog API (<https://vpic.nhtsa.dot.gov/api/>). The data is a U.S. government work and is provided without warranty. Missing values must not be read as "the vehicle does not have that feature".

## Third-party software

ESPHome, `aioesphomeapi`, ESP-IDF and Home Assistant are used as tools and libraries under their own licences; nothing from them is copied into this repository. The external components shipped here (`obd2_isotp`, `obd2_twai_can`) are original code written against their public APIs.
