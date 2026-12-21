"""Regression tests for valves that are unknown, unavailable or missing."""

import asyncio
import unittest
from datetime import timedelta
from unittest.mock import AsyncMock, Mock, patch

from homeassistant.components.climate.const import HVACMode
from homeassistant.const import UnitOfTemperature
from homeassistant.core import CoreState, State

from custom_components.thermostatvalvecontroller import climate

MAIN = "number.main"
EXTRA = "number.extra"


class ValveOutageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.states = {}
        self.tasks = []
        self.commands = []
        hass = Mock(state=CoreState.starting)
        hass.states.get = self.states.get
        hass.services.async_call = AsyncMock(side_effect=self.record_command)
        hass.async_create_task = self.create_task
        with patch.object(climate, "async_entity_id_to_device", return_value=None):
            self.controller = climate.ValveControllerClimate(
                hass=hass,
                name="Room",
                unique_id="room",
                valve_entity_id=MAIN,
                additional_valve_entity_ids=[EXTRA],
                valve_position_mapping={0.0: 10, 0.5: 50, 2.0: 80},
                temp_sensor_entity_id="sensor.room",
                min_temp=7,
                max_temp=35,
                precision=0.1,
                min_cycle_duration=None,
                valve_emergency_position=None,
                target_temp_step=0.5,
                min_temp_change_step=0,
                unit=UnitOfTemperature.CELSIUS,
                presets={},
            )
        self.controller.hass = hass
        self.controller.async_write_ha_state = Mock()
        self.controller._hvac_mode = HVACMode.HEAT
        self.controller._target_temp = 21
        self.controller._current_temp = 20
        self.states[MAIN] = State(MAIN, "50")
        self.states[EXTRA] = State(EXTRA, "50")

    def create_task(self, coro, eager_start=False):
        task = asyncio.Task(
            coro, loop=asyncio.get_running_loop(), eager_start=eager_start
        )
        self.tasks.append(task)
        return task

    async def record_command(self, domain, service, data, blocking):
        self.commands.append((data["entity_id"], data["value"]))

    def change_valve(self, entity_id, state):
        """Change the state of a valve, None removes the entity."""
        old_state = self.states[entity_id]
        new_state = None if state is None else State(entity_id, state)
        self.states[entity_id] = new_state
        self.controller._async_valve_changed(
            Mock(
                data={
                    "entity_id": entity_id,
                    "old_state": old_state,
                    "new_state": new_state,
                }
            )
        )

    async def valve_changed(self, entity_id, state):
        self.change_valve(entity_id, state)
        await asyncio.gather(*self.tasks)

    async def sensor_changed(self, value):
        await self.controller._async_sensor_changed(
            Mock(data={"new_state": State("sensor.room", value)})
        )

    def assert_commands(self, *expected):
        self.assertCountEqual(self.commands, expected)
        self.commands.clear()

    async def test_unknown_valves_receive_commands(self):
        await self.valve_changed(MAIN, "unknown")
        await self.valve_changed(EXTRA, "unknown")
        with self.assertNoLogs(climate._LOGGER, "WARNING"):
            await self.sensor_changed("19.9")
        self.assert_commands((MAIN, 50), (EXTRA, 50))

    async def test_missed_update_is_applied_on_return(self):
        # Neither the cycle time nor the minimum change may delay the update.
        self.controller._min_cycle_duration = timedelta(hours=1)
        self.controller._min_temp_change_step = 5
        self.controller._last_valve_update_temp = 20
        for outage in ("unavailable", None):
            for returned in ("50", "unknown"):
                with self.subTest(outage=outage, returned=returned):
                    self.states[EXTRA] = State(EXTRA, "80")
                    await self.valve_changed(MAIN, outage)
                    await self.controller.async_set_temperature(temperature=17)
                    self.assert_commands((EXTRA, 10))
                    # The position is calculated again when the valve returns.
                    self.controller._target_temp = 25
                    await self.valve_changed(MAIN, returned)
                    self.assert_commands((MAIN, 80))
                    await self.valve_changed(MAIN, "80")
                    self.assert_commands()

    async def test_update_missed_again_while_catching_up_is_applied_on_next_return(
        self,
    ):
        for mode, expected in ((HVACMode.HEAT, 80), (HVACMode.OFF, 10)):
            for error in (None, TimeoutError):
                with self.subTest(mode=mode, error=error):

                    async def fail_again(*args, error=error, **kwargs):
                        await self.record_command(*args, **kwargs)
                        self.change_valve(MAIN, "unavailable")
                        if error:
                            raise error

                    self.controller._target_temp = 25
                    self.states[EXTRA] = State(EXTRA, str(expected))
                    await self.valve_changed(MAIN, "unavailable")
                    await self.controller.async_set_hvac_mode(mode)
                    self.commands.clear()
                    set_value = self.controller.hass.services.async_call
                    set_value.side_effect = fail_again
                    await self.valve_changed(MAIN, "50")
                    self.assert_commands((MAIN, expected))
                    set_value.side_effect = self.record_command
                    await self.valve_changed(MAIN, "50")
                    self.assert_commands((MAIN, expected))
                    # The update is done, another outage does not repeat it.
                    await self.valve_changed(MAIN, "unavailable")
                    await self.valve_changed(MAIN, "50")
                    self.assert_commands()

    async def test_available_valve_that_rejects_the_update_is_not_retried(self):
        async def reject(*args, **kwargs):
            await self.record_command(*args, **kwargs)
            raise ValueError

        await self.valve_changed(MAIN, "unavailable")
        await self.controller.async_set_hvac_mode(HVACMode.OFF)
        self.commands.clear()
        self.controller.hass.services.async_call.side_effect = reject
        await self.valve_changed(MAIN, "unknown")
        self.assert_commands((MAIN, 10))
        for state in ("50", "50", "51"):
            await self.valve_changed(MAIN, state)
        self.assert_commands()

    async def test_only_returned_valve_is_updated(self):
        self.controller._min_temp_change_step = 1
        await self.valve_changed(MAIN, "unavailable")
        await self.sensor_changed("18.9")
        self.assert_commands((EXTRA, 80))
        await self.valve_changed(EXTRA, "80")
        # The change is too small to move the available valve.
        await self.sensor_changed("19.8")
        self.assert_commands()
        self.controller._pending_update_task = pending = Mock()
        pending.done.return_value = False
        await self.valve_changed(MAIN, "10")
        self.assert_commands((MAIN, 50))
        pending.cancel.assert_not_called()
        await self.valve_changed(MAIN, "50")
        # The available valve still follows its own last update at 18.9.
        await self.sensor_changed("19.9")
        self.assert_commands((MAIN, 50), (EXTRA, 50))

    async def test_two_valves_returning_together_get_one_command_each(self):
        for valve in (MAIN, EXTRA):
            await self.valve_changed(valve, "unavailable")
        await self.controller.async_set_temperature(temperature=25)
        for valve in (MAIN, EXTRA):
            self.change_valve(valve, "50")
        await asyncio.gather(*self.tasks)
        self.assert_commands((MAIN, 80), (EXTRA, 80))

    async def test_missed_update_does_not_count_for_the_minimum_change(self):
        self.controller._all_valve_entity_ids = [MAIN]
        self.controller._min_temp_change_step = 1
        self.controller._last_valve_update_temp = 20
        await self.valve_changed(MAIN, "unavailable")
        await self.sensor_changed("21.1")
        await self.sensor_changed("20")
        await self.valve_changed(MAIN, "50")
        await self.sensor_changed("20.9")
        self.assert_commands()
        await self.sensor_changed("21")
        self.assert_commands((MAIN, 10))

    async def test_one_warning_per_outage(self):
        for _ in range(2):
            await self.valve_changed(MAIN, "unavailable")
            with self.assertLogs(climate._LOGGER, "WARNING") as logs:
                for temperature in ("19.9", "19.8", "18", "17"):
                    await self.sensor_changed(temperature)
                await self.controller.async_set_temperature(temperature=22)
            self.assertEqual(len(logs.records), 1)
            self.assertEqual(logs.records[0].levelname, "WARNING")
            self.assertIn(MAIN, logs.output[0])
            await self.valve_changed(MAIN, "50")

    async def test_available_valve_is_not_updated_again_during_an_outage(self):
        await self.valve_changed(MAIN, "unavailable")
        await self.sensor_changed("18")
        self.assert_commands((EXTRA, 80))
        self.states[EXTRA] = State(EXTRA, "80")
        await self.sensor_changed("17.9")
        self.assert_commands()

    async def test_off_during_an_outage_closes_only_the_returned_valve(self):
        for missed, other in ((MAIN, EXTRA), (EXTRA, MAIN)):
            with self.subTest(missed=missed):
                self.controller._hvac_mode = HVACMode.HEAT
                await self.valve_changed(missed, "unavailable")
                await self.controller.async_set_hvac_mode(HVACMode.OFF)
                self.assert_commands((other, 10))
                # Opened manually while the thermostat is off.
                await self.valve_changed(other, "40")
                await self.valve_changed(missed, "50")
                self.assert_commands((missed, 10))

    async def test_manual_position_is_kept_while_off_without_a_missed_update(self):
        self.controller._hvac_mode = HVACMode.OFF
        with self.assertNoLogs(climate._LOGGER, "WARNING"):
            for valve in (MAIN, EXTRA):
                await self.valve_changed(valve, "unavailable")
                await self.sensor_changed("15")
                await self.valve_changed(valve, "40")
        self.assert_commands()

    async def test_blank_emergency_position_sends_nothing_on_return(self):
        await self.valve_changed(MAIN, "unavailable")
        await self.controller.async_set_temperature(temperature=25)
        self.assert_commands((EXTRA, 80))
        await self.sensor_changed("unavailable")
        await self.valve_changed(MAIN, "50")
        self.assert_commands()

    async def test_valves_that_appear_after_the_start_are_updated(self):
        for mode, expected in (("heat", 80), ("off", 10)):
            for initial in ("unavailable", None):
                with self.subTest(mode=mode, initial=initial):
                    self.states["sensor.room"] = State("sensor.room", "20")
                    for valve in (MAIN, EXTRA):
                        self.states[valve] = initial and State(valve, initial)
                    self.controller.async_get_last_state = AsyncMock(
                        return_value=State("climate.room", mode, {"temperature": 25})
                    )
                    with patch.object(climate, "async_track_state_change_event"):
                        await self.controller.async_added_to_hass()
                    (_, startup), _ = (
                        self.controller.hass.bus.async_listen_once.call_args
                    )
                    startup(Mock())
                    await asyncio.gather(*self.tasks)
                    self.assert_commands()
                    await self.valve_changed(MAIN, "50")
                    self.assert_commands((MAIN, expected))
                    await self.valve_changed(EXTRA, "50")
                    self.assert_commands((EXTRA, expected))
