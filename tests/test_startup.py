"""Regression tests for the valve position after creating or reloading an entry."""

import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch

from homeassistant.components.climate.const import HVACMode
from homeassistant.const import EVENT_HOMEASSISTANT_START, UnitOfTemperature
from homeassistant.core import CoreState

from custom_components.thermostatvalvecontroller import climate


class StartupTests(unittest.IsolatedAsyncioTestCase):
    def create_task(self, coro, eager_start=False):
        """Start tasks like Home Assistant does and keep them to wait for them."""
        task = asyncio.Task(
            coro, loop=asyncio.get_running_loop(), eager_start=eager_start
        )
        self.tasks.append(task)
        return task

    async def add_controller(self, last_state=None, hass_state=CoreState.running):
        """Add the entity with a room temperature of 20 and an open valve."""
        states = {"sensor.room": Mock(state="20"), "number.valve": Mock(state="50")}
        hass = Mock(state=hass_state)
        hass.states.get = states.get
        hass.services.async_call = self.set_value = AsyncMock()
        hass.async_create_task = self.create_task
        self.tasks = []
        with patch.object(climate, "async_entity_id_to_device", return_value=None):
            controller = climate.ValveControllerClimate(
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
        controller.hass = hass
        controller.async_write_ha_state = Mock()
        controller.async_get_last_state = AsyncMock(return_value=last_state)
        with patch.object(climate, "async_track_state_change_event"):
            await controller.async_added_to_hass()
        await asyncio.gather(*self.tasks)
        return controller

    def assert_valve_position(self, position):
        self.set_value.assert_awaited_once_with(
            "number",
            "set_value",
            {"entity_id": "number.valve", "value": position},
            blocking=True,
        )

    async def test_new_entry_closes_the_valve(self):
        controller = await self.add_controller()
        self.assertEqual(controller.hvac_mode, HVACMode.OFF)
        self.assert_valve_position(10)

    async def test_reload_while_off_closes_the_valve(self):
        last_state = Mock(
            state="off", attributes={"temperature": 21, "preset_mode": "none"}
        )
        controller = await self.add_controller(last_state)
        self.assertEqual(controller.hvac_mode, HVACMode.OFF)
        self.assert_valve_position(10)

    async def test_reload_while_heating_uses_the_restored_target(self):
        for target, expected in ((17, 10), (23, 80)):
            with self.subTest(target=target):
                last_state = Mock(
                    state="heat",
                    attributes={"temperature": target, "preset_mode": "none"},
                )
                controller = await self.add_controller(last_state)
                self.assertEqual(controller.hvac_mode, HVACMode.HEAT)
                self.assertEqual(controller.native_target_temperature, target)
                self.assert_valve_position(expected)

    async def test_home_assistant_start_waits_for_the_start_event(self):
        last_state = Mock(
            state="heat", attributes={"temperature": 17, "preset_mode": "none"}
        )
        controller = await self.add_controller(last_state, CoreState.starting)
        self.set_value.assert_not_awaited()
        (event_type, startup), _ = controller.hass.bus.async_listen_once.call_args
        self.assertEqual(event_type, EVENT_HOMEASSISTANT_START)
        startup(Mock())
        await asyncio.gather(*self.tasks)
        self.assert_valve_position(10)
