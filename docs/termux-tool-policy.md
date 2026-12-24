# Termux quality tool compatibility

Forge CI 0.12.3 accepts stable Termux Ruff versions >=0.17.6,<0.18.0.
Other centrally managed quality tools retain their exact pins. Native Ruff
must not be installed or repaired using pip. Inspect `pkg policy ruff`
when the installed version is incompatible. Install missing packages only;
do not run blanket upgrades as part of quality provisioning.

Actual executable versions are included in environment fingerprints and
release validation receipts. A compatible upgrade still invalidates prior
evidence. Compatibility does not imply identical lint or formatting output.

Consumer audit: WeatherForge main and rc/v0.1.1 explicitly run
`pkg install ruff python-pillow`; replace with missing-only package checks
during consumer migration. MusicForge and SDRForge use pip --upgrade with
native NumPy/SciPy linking and require review of their dependency constraints.
NetworkForge and MessagingForge use the shared provisioner without an explicit
upgrade flag. OpenRoadCode drops Ruff constraints for its specialized setup;
review its platform ownership separately. No consumer changes are made here.
