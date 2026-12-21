"""Regression tests for the optional emergency valve position."""

import asyncio
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock, call, patch

from homeassistant.components.climate.const import HVACMode
from homeassistant.const import UnitOfTemperature

from custom_components.thermostatvalvecontroller import climate
from custom_components.thermostatvalvecontroller.config_flow import ConfigFlowHandler
from custom_components.thermostatvalvecontroller.const import (
    CONF_VALVE_EMERGENCY_POSITION,
)

VALVE_FIELDS = {
    "temperature_sensor_entity_id": "sensor.room",
    "valve_entity_id": "number.main",
}


class EmergencyPositionFlowTests(unittest.IsolatedAsyncioTestCase):
    def suggested_position(self, form):
        for field in form["data_schema"].schema:
            if field == CONF_VALVE_EMERGENCY_POSITION:
                return (field.description or {}).get("suggested_value")
        self.fail("Emergency position field is missing")

    async def test_setup_accepts_or_clears_suggestion(self):
        for position in (25, None):
            with self.subTest(position=position):
                flow = ConfigFlowHandler()
                form = await flow.async_step_user()
                self.assertEqual(self.suggested_position(form), 25)
                fields = {"name": "Room", **VALVE_FIELDS}
                if position is not None:
                    fields[CONF_VALVE_EMERGENCY_POSITION] = position
                form = await flow.async_step_user(form["data_schema"](fields))
                form = await flow.async_step_valve_position(form["data_schema"]({}))
                form = await flow.async_step_thermostat(form["data_schema"]({}))
                result = await flow.async_step_presets(form["data_schema"]({}))
                if position is None:
                    self.assertNotIn(CONF_VALVE_EMERGENCY_POSITION, result["options"])
                else:
                    self.assertEqual(
                        result["options"][CONF_VALVE_EMERGENCY_POSITION], 25
                    )

    async def test_clear_saved_position_then_set_zero(self):
        entry = Mock()
        entry.options = {**VALVE_FIELDS, CONF_VALVE_EMERGENCY_POSITION: 40}
        for previous, position in ((40, None), (None, 0), (0, 0)):
            with self.subTest(previous=previous, position=position):
                flow = ConfigFlowHandler.async_get_options_flow(entry)
                flow.hass = Mock()
                form = await flow.async_step_valve()
                self.assertEqual(self.suggested_position(form), previous)
                fields = VALVE_FIELDS.copy()
                if position is not None:
                    fields[CONF_VALVE_EMERGENCY_POSITION] = position
                result = await flow.async_step_valve(form["data_schema"](fields))
                entry.options = result["data"]
                if position is None:
                    self.assertNotIn(CONF_VALVE_EMERGENCY_POSITION, entry.options)
                else:
                    self.assertEqual(entry.options[CONF_VALVE_EMERGENCY_POSITION], 0)


class EmergencyValveControlTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        hass = Mock()
        hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
        hass.states.get.return_value.state = "18"
        hass.states.get.return_value.last_changed = datetime.now(UTC)
        hass.services.async_call = self.set_value = AsyncMock()
        hass.async_create_task = asyncio.create_task
        # Older entries and entries saved with an empty field both omit the key.
        entry = Mock(
            title="Room",
            entry_id="room",
            options={
                **VALVE_FIELDS,
                "additional_valve_entity_ids": ["input_number.extra"],
                "position_mapping": {"0": 10, "1": 80},
                "min_temp_change_step": 1,
            },
        )
        entities = []
        with (
            patch.object(climate.er, "async_get"),
            patch.object(climate, "async_entity_id_to_device", return_value=None),
        ):
            await climate.async_setup_entry(hass, entry, entities.extend)
        (self.controller,) = entities
        self.controller.hass = hass
        self.controller.async_write_ha_state = Mock()
        self.controller._hvac_mode = HVACMode.HEAT
        self.controller._target_temp = 22

    def assert_both_valves(self, position):
        self.assertCountEqual(
            self.set_value.await_args_list,
            [
                call(
                    "number",
                    "set_value",
                    {"entity_id": "number.main", "value": position},
                    blocking=True,
                ),
                call(
                    "input_number",
                    "set_value",
                    {"entity_id": "input_number.extra", "value": position},
                    blocking=True,
                ),
            ],
        )

    async def sensor_changed(self, value):
        event = Mock()
        event.data = {"new_state": Mock(state=value)}
        await self.controller._async_sensor_changed(event)

    async def test_configured_emergency_positions(self):
        for position, expected in ((25, 25), (0, 10), (40.5, 40.5)):
            with self.subTest(position=position):
                self.controller._valve_emergency_position = position
                self.set_value.reset_mock()
                await self.sensor_changed("unavailable")
                self.assert_both_valves(expected)

    async def test_forced_updates_and_explicit_off(self):
        for current, target in ((None, 22), (20, None), (None, None)):
            with self.subTest(current=current, target=target):
                self.controller._current_temp = current
                self.controller._target_temp = target
                await self.controller._async_control_heating(force=True)
                self.set_value.assert_not_awaited()
        await self.controller.async_set_hvac_mode(HVACMode.OFF)
        self.assert_both_valves(10)

    async def test_sensor_recovery_after_deferred_updates(self):
        await self.sensor_changed("20")
        self.assert_both_valves(80)
        self.set_value.reset_mock()

        # A timer scheduled before the outage must recheck the sensor when it fires.
        self.controller._min_cycle_duration = timedelta(milliseconds=10)
        with patch.object(climate.condition, "state", return_value=False):
            await self.sensor_changed("19")
            timer = self.controller._pending_update_task
            await self.sensor_changed("unavailable")
            await timer
        self.set_value.assert_not_awaited()

        # The same reading as before the outage must still respect the cycle time.
        with patch.object(climate.condition, "state", side_effect=[False, True]):
            await self.sensor_changed("20")
            self.set_value.assert_not_awaited()
            await self.controller._pending_update_task
        self.assert_both_valves(80)
