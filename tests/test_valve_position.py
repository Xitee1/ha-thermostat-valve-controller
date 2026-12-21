"""Regression tests for temperature-based valve control."""

import unittest
from unittest.mock import AsyncMock, Mock, patch

from homeassistant.components.climate.const import HVACMode
from homeassistant.const import UnitOfTemperature

from custom_components.thermostatvalvecontroller.climate import ValveControllerClimate


class ValvePositionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        hass = Mock()
        hass.states.get.return_value.state = "12"
        hass.services.async_call = AsyncMock()
        with patch(
            "custom_components.thermostatvalvecontroller.climate.async_entity_id_to_device",
            return_value=None,
        ):
            self.controller = ValveControllerClimate(
                hass=hass,
                name="Test thermostat",
                unique_id="test_thermostat",
                valve_entity_id="number.valve",
                additional_valve_entity_ids=[],
                valve_position_mapping={
                    -0.2: 0,
                    -0.1: 15,
                    0.0: 25,
                    0.1: 35,
                    0.2: 50,
                    0.4: 80,
                    0.7: 90,
                    1.0: 100,
                    1.3: 120,
                    1.7: 150,
                    2.0: 180,
                },
                temp_sensor_entity_id="sensor.temperature",
                min_temp=-5,
                max_temp=35,
                precision=0.1,
                min_cycle_duration=None,
                valve_emergency_position=42,
                target_temp_step=0.1,
                min_temp_change_step=0,
                unit=UnitOfTemperature.CELSIUS,
                presets={},
            )
        self.controller.hass = hass
        self.controller._hvac_mode = HVACMode.HEAT

    async def assert_valve_position(self, current, target, expected):
        self.controller._current_temp = current
        self.controller._target_temp = target
        service = self.controller.hass.services.async_call
        service.reset_mock()
        await self.controller._async_control_heating()
        service.assert_awaited_once_with(
            "number",
            "set_value",
            {"entity_id": "number.valve", "value": expected},
            blocking=True,
        )

    async def test_zero_and_missing_temperatures(self):
        for current, target, expected in (
            (0.0, 3.0, 180),
            (3.0, 0.0, 0),
            (0.0, 0.0, 15),
            (None, 0.0, 42),
            (0.0, None, 42),
            (None, None, 42),
        ):
            with self.subTest(current=current, target=target):
                await self.assert_valve_position(current, target, expected)

    async def test_thresholds_use_the_rounded_difference(self):
        target = 21.1
        for current, expected in (
            (21.4, 0),    # Below the lowest threshold.
            (21.3, 0),    # Exactly -0.2.
            (21.2, 0),    # Exactly -0.1.
            (21.1, 15),   # Exactly 0.0.
            (21.0, 25),   # Exactly 0.1.
            (20.9, 35),   # 21.1 - 20.9 is slightly above 0.2 before rounding.
            (20.8, 50),   # Above 0.2.
            (19.5, 120),  # Below 1.7.
            (19.4, 120),  # Exactly 1.7.
            (19.3, 150),  # Above 1.7.
            (19.2, 150),  # Below the highest threshold.
            (19.1, 150),  # Exactly 2.0.
            (19.09, 150),  # 2.01 still rounds to 2.0.
            (19.0, 180),  # Above the highest threshold.
        ):
            with self.subTest(current=current, target=target):
                await self.assert_valve_position(current, target, expected)
