"""Regression tests for the set_temperature action."""

import unittest
from unittest.mock import AsyncMock, Mock, patch

from homeassistant.components.climate.const import HVACMode
from homeassistant.const import UnitOfTemperature
from homeassistant.exceptions import ServiceValidationError

from custom_components.thermostatvalvecontroller import climate


class SetTemperatureTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        hass = Mock()
        hass.states.get.return_value.state = "50"
        hass.services.async_call = self.set_value = AsyncMock()
        with patch.object(climate, "async_entity_id_to_device", return_value=None):
            self.controller = climate.ValveControllerClimate(
                hass=hass,
                name="Room",
                unique_id="room",
                valve_entity_id="number.valve",
                additional_valve_entity_ids=[],
                valve_position_mapping={0.0: 10, 0.5: 80},
                temp_sensor_entity_id="sensor.room",
                min_temp=7,
                max_temp=35,
                precision=0.1,
                min_cycle_duration=None,
                valve_emergency_position=25,
                target_temp_step=0.5,
                min_temp_change_step=0,
                unit=UnitOfTemperature.CELSIUS,
                presets={"comfort": 21},
            )
        self.controller.hass = hass
        self.controller.async_write_ha_state = Mock()
        self.controller._current_temp = 20

    async def test_target_and_mode_are_applied_with_one_valve_update(self):
        for before, requested, after, expected in (
            (HVACMode.OFF, HVACMode.HEAT, HVACMode.HEAT, 80),
            (HVACMode.HEAT, HVACMode.OFF, HVACMode.OFF, 10),
            (HVACMode.HEAT, None, HVACMode.HEAT, 80),
            (HVACMode.OFF, None, HVACMode.OFF, 10),
        ):
            with self.subTest(before=before, requested=requested):
                self.controller._hvac_mode = before
                self.set_value.reset_mock()
                kwargs = {"temperature": 22.5}
                if requested is not None:
                    kwargs["hvac_mode"] = requested
                await self.controller.async_set_temperature(**kwargs)
                self.assertEqual(self.controller.hvac_mode, after)
                self.assertEqual(self.controller.native_target_temperature, 22.5)
                self.set_value.assert_awaited_once_with(
                    "number",
                    "set_value",
                    {"entity_id": "number.valve", "value": expected},
                    blocking=True,
                )

    async def test_unsupported_mode_changes_nothing(self):
        self.controller._hvac_mode = HVACMode.HEAT
        self.controller._attr_preset_mode = "comfort"
        with self.assertRaises(ServiceValidationError):
            await self.controller.async_set_temperature(
                temperature=22.5, hvac_mode=HVACMode.COOL
            )
        self.assertEqual(self.controller.hvac_mode, HVACMode.HEAT)
        self.assertEqual(self.controller.native_target_temperature, 21)
        self.assertEqual(self.controller.preset_mode, "comfort")
        self.set_value.assert_not_awaited()
