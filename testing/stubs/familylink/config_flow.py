"""One step: the fake household's address (the lab gives http://127.0.0.1:18100)."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult

DOMAIN = "familylink"


class StubFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            await self.async_set_unique_id(DOMAIN)
            self._abort_if_unique_id_configured()
            return self.async_create_entry(title="Family Link (lab)", data=user_input)
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required("base_url", default="http://127.0.0.1:18100"): str,
                    # The real integration polls each minute and keeps a failed poll's last data for 15 minutes
                    vol.Optional("scan_seconds", default=60): vol.All(vol.Coerce(int), vol.Range(min=5, max=3600)),
                    vol.Optional("cache_seconds", default=900): vol.All(vol.Coerce(int), vol.Range(min=0, max=3600)),
                }
            ),
        )
