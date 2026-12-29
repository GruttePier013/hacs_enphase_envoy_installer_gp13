"""The Enphase Envoy integration."""

from __future__ import annotations

import asyncio
import copy
import logging
import time
from datetime import datetime, timedelta

import httpx
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_HOST,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_TOKEN,
    CONF_USERNAME,
    EVENT_HOMEASSISTANT_STOP,
)
from homeassistant.core import (
    CoreState,
    Event,
    HomeAssistant,
    callback,
)
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import Throttle

from .const import (
    CONF_SERIAL,
    CONF_TOKEN_SOURCE,
    COORDINATOR,
    DEFAULT_DPEL_MIN_INTERVAL,
    DEFAULT_GETDATA_TIMEOUT,
    DEFAULT_REALTIME_UPDATE_THROTTLE,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_TOKEN_REFRESH_BUFFER,
    DOMAIN,
    DPEL,
    FULL_DATA_RETRY_SECONDS,
    LIVE_UPDATEABLE_ENTITIES,
    LIVE_VALUE_SECONDS,
    NAME,
    PLATFORMS,
    READER,
    REALTIME_MONITOR,
    STORAGE_KEY,
    STORAGE_VERSION,
)
from .dpel import DpelCommander
from .envoy_reader import (
    EnlightenError,
    EnvoyError,
    EnvoyReader,
    EnvoyReaderError,
    ManualTokenError,
    StreamData,
)
from .realtime import RealtimeMonitor
from .services import async_setup_services
from .token_issue import async_check_token, async_delete_token_issue

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the actions of the integration."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Enphase Envoy from a config entry."""

    task: asyncio.Future | None = None
    config = entry.data
    options = entry.options
    name = config[CONF_NAME]

    # Setup persistent storage, to save tokens between home assistant restarts
    store = Store(hass, STORAGE_VERSION, f"{STORAGE_KEY}.{entry.entry_id}")

    disabled_endpoints = options.get("disabled_endpoints", [])
    if (
        not options.get("enable_pcu_comm_check")
        and "endpoint_pcu_comm_check" not in disabled_endpoints
    ):
        disabled_endpoints = copy.copy(disabled_endpoints)
        disabled_endpoints.append("endpoint_pcu_comm_check")

    envoy_reader = EnvoyReader(
        config[CONF_HOST],
        enlighten_user=config.get(CONF_USERNAME),
        enlighten_pass=config.get(CONF_PASSWORD),
        inverters=True,
        enlighten_serial_num=config[CONF_SERIAL],
        store=store,
        disable_negative_production=options.get("disable_negative_production", False),
        disabled_endpoints=disabled_endpoints,
        lifetime_production_correction=options.get("lifetime_production_correction", 0),
        device_data_endpoint=(
            "endpoint_devstatus"
            if options.get("devstatus_device_data", False)
            else "endpoint_device_data"
        ),
        token_source=config.get(CONF_TOKEN_SOURCE),
        manual_token=config.get(CONF_TOKEN),
        token_refresh_buffer_seconds=DEFAULT_TOKEN_REFRESH_BUFFER,
        reuse_connections=options.get("reuse_connections", True),
    )
    entry.async_on_unload(envoy_reader.async_close)
    await envoy_reader._sync_store(load=True)

    # Keep the Enphase token fresh in the background, so a slow or failing
    # cloud refresh never blocks or fails the data polling cycle.
    token_refresh_task = asyncio.create_task(envoy_reader.run_token_refresh_loop())

    # The unload callbacks also run when setup fails, so a config entry that is
    # being retried does not leave a refresh loop behind on every attempt.
    @callback
    def _cancel_token_refresh() -> None:
        token_refresh_task.cancel()

    entry.async_on_unload(_cancel_token_refresh)

    async def async_update_data():
        """Fetch data from API endpoint."""
        data = {}
        async with asyncio.timeout(
            options.get("getdata_timeout", DEFAULT_GETDATA_TIMEOUT)
        ):
            try:
                await envoy_reader.get_data()
            except (httpx.HTTPStatusError, ManualTokenError) as err:
                raise ConfigEntryAuthFailed from err
            except (httpx.HTTPError, EnlightenError, EnvoyError) as err:
                raise UpdateFailed(f"Error communicating with API: {err}") from err

            # The envoy_reader.all_values will adjust production values, based on option key
            data = envoy_reader.all_values
            unconfirmed_values = envoy_reader.unconfirmed_values(data)
            data["unavailable_values"] = envoy_reader.unavailable_values
            data["unconfirmed_values"] = unconfirmed_values

        dpel.apply_pending(data)
        # A poll must not put an older value over the one of the realtime stream.
        for key, received in live_values.items():
            if time.monotonic() - received < LIVE_VALUE_SECONDS + throttle_seconds:
                data[key] = coordinator.data[key]
                data["unconfirmed_values"].pop(key, None)
                if key in data["unavailable_values"]:
                    data["unavailable_values"].remove(key)

        await envoy_reader._sync_store()
        return data

    coordinator = DataUpdateCoordinator(
        hass,
        _LOGGER,
        config_entry=entry,
        name=f"envoy {name}",
        update_method=async_update_data,
        update_interval=timedelta(
            seconds=options.get("time_between_update", DEFAULT_SCAN_INTERVAL)
        ),
    )

    live_entities: dict = {}
    # When the realtime stream last sent a value, by key.
    live_values: dict[str, float] = {}
    throttle_seconds = options.get(
        "realtime_update_throttle", DEFAULT_REALTIME_UPDATE_THROTTLE
    )
    monitor = (
        RealtimeMonitor(throttle_seconds)
        if options.get("enable_realtime_updates", False)
        else None
    )
    dpel = DpelCommander(
        hass,
        coordinator,
        envoy_reader,
        options.get("dpel_min_interval", DEFAULT_DPEL_MIN_INTERVAL),
    )

    try:
        await coordinator.async_config_entry_first_refresh()
    except ConfigEntryAuthFailed as err:
        # A rejected manual token needs a new token, not reduced polling.
        if isinstance(err.__cause__, ManualTokenError):
            raise
        envoy_reader.get_inverters = False
        await coordinator.async_config_entry_first_refresh()

        async def _async_retry_full_data(_: datetime) -> None:
            """Set up all entities as soon as the Envoy gives access again."""
            try:
                await envoy_reader.get_data(force=True)
            except (httpx.HTTPError, EnvoyReaderError) as retry_err:
                _LOGGER.debug("Still no access to all data: %s", retry_err)
            else:
                _LOGGER.info("All data can be fetched again, reloading")
                hass.config_entries.async_schedule_reload(entry.entry_id)

        _LOGGER.warning(
            "The Envoy refuses access to part of the data, trying again every %s minutes",
            FULL_DATA_RETRY_SECONDS // 60,
        )
        entry.async_on_unload(
            async_track_time_interval(
                hass,
                _async_retry_full_data,
                timedelta(seconds=FULL_DATA_RETRY_SECONDS),
            )
        )

    if not entry.unique_id:
        try:
            serial = await envoy_reader.get_full_serial_number()
        except httpx.HTTPError:
            pass
        else:
            hass.config_entries.async_update_entry(entry, unique_id=serial)

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {
        COORDINATOR: coordinator,
        NAME: name,
        READER: envoy_reader,
        DPEL: dpel,
        LIVE_UPDATEABLE_ENTITIES: live_entities,
        REALTIME_MONITOR: monitor,
    }

    # Create the Envoy device before the platforms are set up, so the inverter,
    # relay and battery devices can reference it as their via device. The
    # entities of the Envoy device itself fill in the remaining details.
    if entry.unique_id:
        dr.async_get(hass).async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, entry.unique_id)},
            manufacturer="Enphase",
            name=name,
        )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    @callback
    def _check_token() -> None:
        async_check_token(hass, entry, envoy_reader)

    _check_token()
    entry.async_on_unload(coordinator.async_add_listener(_check_token))

    # Finally, start measuring production counters
    time_between_realtime_updates = timedelta(seconds=throttle_seconds)

    @Throttle(time_between_realtime_updates)
    def update_production_meters(streamdata: StreamData):
        monitor.updated()
        new_data = {}
        total_production = 0
        total_consumption = 0
        total_net_consumption = 0

        # Only use the meter sections for CT types that are actually
        # installed; the Envoy omits the other sections from /stream/meter.
        production_phases = (
            streamdata.production if envoy_reader.production_ct_enabled else {}
        )
        consumption_phases = (
            streamdata.consumption if envoy_reader.consumption_ct_enabled else {}
        )
        net_phases = (
            streamdata.net_consumption if envoy_reader.consumption_ct_enabled else {}
        )
        # Phase electrical values (voltage, frequency, ...) come from the
        # production meter when present, otherwise from the consumption meter.
        electrical_source = production_phases or consumption_phases

        for phase in ["l1", "l2", "l3"]:
            if phase in production_phases:
                production_watts = envoy_reader.process_production_value(
                    production_phases[phase].watts
                )
                total_production += production_watts
                new_data["production_" + phase] = production_watts

            if phase in consumption_phases:
                consumption_watts = consumption_phases[phase].watts
                total_consumption += consumption_watts
                new_data["consumption_" + phase] = consumption_watts

            if phase in net_phases:
                net_consumption_watts = net_phases[phase].watts
                total_net_consumption += net_consumption_watts
                new_data["net_consumption_" + phase] = net_consumption_watts

            if phase in electrical_source:
                phase_data = electrical_source[phase]
                new_data.update(
                    {
                        "voltage_" + phase: phase_data.volt,
                        "ampere_" + phase: phase_data.amps,
                        "apparent_power_" + phase: phase_data.volt_ampere,
                        "power_factor_" + phase: phase_data.pf,
                        "reactive_power_" + phase: phase_data.var,
                        "frequency_" + phase: phase_data.hz,
                    }
                )

        if production_phases:
            new_data["production"] = total_production
        if consumption_phases:
            new_data["consumption"] = total_consumption
        if net_phases:
            new_data["net_consumption"] = total_net_consumption

        for key, value in new_data.items():
            if key in live_entities:
                live_values[key] = time.monotonic()
            if live_entities.get(key, False) and coordinator.data.get(key) != value:
                # Update the value in the coordinator
                coordinator.data[key] = value

                # Let hass know the data is updated
                if live_entities[key].hass:
                    live_entities[key].async_write_ha_state()

    def process_stream_message(streamdata: StreamData) -> None:
        # Measured before the throttle, which skips the messages that come
        # sooner than the configured interval.
        monitor.message_received()
        update_production_meters(streamdata)

    async def read_realtime_updates() -> None:
        while (
            hass.state == CoreState.not_running
            or hass.is_running
            and options.get("enable_realtime_updates", False)
        ):
            result = await envoy_reader.stream_reader(
                meter_callback=process_stream_message
            )
            monitor.connection_lost()
            if not result:
                # If result is False, then we are done reconnecting
                _LOGGER.warning(
                    "Reading /stream/meter failed, stopping realtime updates"
                )
                return

            _LOGGER.debug("Re-connecting /stream/meter")
            # throttle reconnect attempts
            await asyncio.sleep(30)

    if options.get("enable_realtime_updates", False):
        # Setup a home assistant task (that will never die...)
        _LOGGER.debug("Starting loop for /stream/meter")
        task = asyncio.create_task(read_realtime_updates())

    @callback
    async def _async_stop(_: Event) -> None:
        await dpel.async_shutdown()

        _LOGGER.debug("Stopping loop for /stream/meter")
        await _cancel_realtime_task(task)

        hass.data[DOMAIN][entry.entry_id]["realtime_loop"] = False

        if token_refresh_task and not token_refresh_task.done():
            _LOGGER.debug("Stopping token refresh loop")
            await _cancel_realtime_task(token_refresh_task)
            hass.data[DOMAIN][entry.entry_id]["token_refresh_loop"] = False

    # Make sure task is cancelled on shutdown (or tests complete)
    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop)
    )

    # Save the task to be able to cancel it when unloading
    hass.data[DOMAIN][entry.entry_id]["realtime_loop"] = task
    hass.data[DOMAIN][entry.entry_id]["token_refresh_loop"] = token_refresh_task
    return True


async def _cancel_realtime_task(task: asyncio.Future | None) -> None:
    if not task:
        _LOGGER.debug("No task to cancel")
        return

    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    except Exception:
        _LOGGER.exception(
            "While waiting for task to be cancelled, an exception occured"
        )


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""

    await hass.data[DOMAIN][entry.entry_id][DPEL].async_shutdown()

    if task := hass.data[DOMAIN][entry.entry_id].get("realtime_loop"):
        _LOGGER.debug("Stopping loop for /stream/meter")
        await _cancel_realtime_task(task)

        hass.data[DOMAIN][entry.entry_id]["realtime_loop"] = False

    if task := hass.data[DOMAIN][entry.entry_id].get("token_refresh_loop"):
        _LOGGER.debug("Stopping token refresh loop")
        await _cancel_realtime_task(task)

        hass.data[DOMAIN][entry.entry_id]["token_refresh_loop"] = False

    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id)
        if entry.disabled_by:
            async_delete_token_issue(hass, entry)
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Clean up after a config entry was removed."""
    async_delete_token_issue(hass, entry)
