# Remeha Home API
__All of the following information was obtained by sniffing the app traffic.__
__Please use this information responsibly.__

The API used by the Remeha Home app is located at `https://api.bdrthermea.net/Mobile/api/`.
To make requests to the API, a valid OAuth2 token is required.
This token can be obtained by authenticating with BDR B2C OAuth2 API.

All API requests should have the following two headers:
```
Authorization: Bearer <token>
Ocp-Apim-Subscription-Key: df605c5470d846fc91e848b1cc653ddf
```

Each of the following sections gives an example of the output for the different endpoints.

## GET `/homes/dashboard`
This endpoint is used to get the dashboard information that is shown when the app is first opened.

Response:
```json
{
  "appliances": [
    {
      "applianceId": "<appliance uuid>",
      "applianceOnline": true,
      "applianceConnectionStatus": "Connected",
      "applianceType": "Boiler",
      "pairingStatus": "Paired",
      "houseName": "Home",
      "errorStatus": "Running",
      "activeThermalMode": "Idle",
      "operatingMode": "AutomaticHeating",
      "outdoorTemperatureInformation": {
        "outdoorTemperatureSource": "None",
        "internetOutdoorTemperature": null,
        "applianceOutdoorTemperature": null,
        "utilizeOutdoorTemperature": null,
        "internetOutdoorTemperatureExpected": false,
        "isDayTime": true,
        "weatherCode": "light fog",
        "cloudOutdoorTemperature": -2,
        "cloudOutdoorTemperatureStatus": "Ok"
      },
      "currentTimestamp": null,
      "holidaySchedule": {
        "startTime": "0001-01-01T00:00:00Z",
        "endTime": "0001-01-01T00:00:00Z",
        "active": false
      },
      "autoFillingMode": "Disabled",
      "autoFilling": {
        "mode": "Disabled",
        "status": "Standby"
      },
      "waterPressure": 1.4,
      "waterPressureOK": true,
      "capabilityEnergyConsumption": true,
      "capabilityCooling": false,
      "capabilityPreHeat": true,
      "capabilityMultiSchedule": true,
      "capabilityPowerSettings": false,
      "capabilityOutdoorTemperature": true,
      "capabilityUtilizeOutdoorTemperature": false,
      "capabilityInternetOutdoorTemperatureExpected": true,
      "hasOverwrittenActivityNames": true,
      "gasCalorificValue": 10.8134,
      "isActive": true,
      "hotWaterZones": [
        {
          "hotWaterZoneId": "<hot water zone uuid>",
          "applianceId": "<appliance uuid>",
          "name": "DHW",
          "zoneType": "DHW",
          "dhwZoneMode": "Off",
          "dhwStatus": "Idle",
          "dhwType": "Combi",
          "nextSwitchActivity": "Reduced",
          "capabilityBoostMode": true,
          "dhwTemperature": null,
          "targetSetpoint": 60.0,
          "reducedSetpoint": 15.0,
          "comfortSetPoint": 60.0,
          "setPointMin": 40.0,
          "setPointMax": 65.0,
          "setPointRanges": {
            "comfortSetpointMin": 40.0,
            "comfortSetpointMax": 65.0,
            "reducedSetpointMin": 10.0,
            "reducedSetpointMax": 60.0
          },
          "boostDuration": null,
          "boostModeEndTime": null,
          "nextSwitchTime": "2025-02-13T22:00:00Z",
          "activeDwhTimeProgramNumber": 1
        }
      ],
      "climateZones": [
        {
          "climateZoneId": "<climate zone uuid>",
          "applianceId": "<appliance uuid>",
          "name": "Woonkamer",
          "zoneIcon": 3,
          "zoneType": "CH",
          "activeComfortDemand": "Idle",
          "zoneMode": "Scheduling",
          "controlStrategy": "Automatic",
          "firePlaceModeActive": false,
          "capabilityFirePlaceMode": true,
          "roomTemperature": 16.0,
          "setPoint": 16.0,
          "nextSetpoint": 19.0,
          "nextSwitchTime": "2025-02-13T17:30:00Z",
          "setPointMin": 5.0,
          "setPointMax": 30.0,
          "currentScheduleSetPoint": 16.0,
          "activeHeatingClimateTimeProgramNumber": 1,
          "capabilityCooling": false,
          "capabilityTemporaryOverrideEndTime": true,
          "preHeat": {
            "enabled": false,
            "active": false
          },
          "temporaryOverride": {
            "endTime": "0001-01-01T00:00:00Z"
          }
        }
      ],
      "solarThermals": []
    }
  ]
}
```

## POST `/climate-zones/{climate_zone_id}/modes/manual`
Set the climate zone to manual mode.

Request:
```json
{
  "roomTemperatureSetPoint": 16.0
}
```

## POST `/climate-zones/{climate_zone_id}/modes/schedule`
Set the climate zone to schedule mode.
The `heatingProgramId` (1-3) also selects the heating program.
If the appliance is `Off`, this switches the whole appliance back on.

Request:
```json
{
  "heatingProgramId": 1
}
```

## POST `/climate-zones/{climate_zone_id}/modes/temporary-override`
Set the climate zone to temporary override mode. `endTime` is optional and in UTC; without it the override lasts until the next switch point.

Request:
```json
{
  "roomTemperatureSetPoint": 20.0,
  "endTime": "2026-11-27T21:00:00Z"
}
```

## POST `/climate-zones/{climate_zone_id}/modes/anti-frost`
Set the climate zone to anti-frost (off) mode.

## POST `/climate-zones/{climate_zone_id}/modes/fireplacemode`
Enable or disable fireplace mode.

Request:
```json
{
  "fireplaceModeActive": true
}
```

## POST `/hot-water-zones/{hot_water_zone_id}/modes/anti-frost`
Switch to the Eco mode for the hot water zone.

## POST `/hot-water-zones/{hot_water_zone_id}/modes/schedule`
Switch to the Schedule mode for the hot water zone.

## POST `/hot-water-zones/{hot_water_zone_id}/modes/continuous-comfort`
Switch to the Comfort mode for the hot water zone.

## POST `/hot-water-zones/{hot_water_zone_id}/modes/boost`
Activate the Boost mode for the hot water zone. This boosts the hot water to the comfort target set point for 30 minutes.
Note: This mode can only be activated when the hot water zone is currently in Schedule mode.

## POST `/hot-water-zones/{hot_water_zone_id}/reduced-setpoint`
Set the target temperature of the Eco mode for the hot water zone.

Request:
```json
{
  "reducedSetpoint": 45.0
}
```

## POST `/hot-water-zones/{hot_water_zone_id}/comfort-setpoint`
Set the target temperature of the Comfort mode for the hot water zone.

Request:
```json
{
  "comfortSetpoint": 60.0
}
```

## GET `/appliances/{appliance_id}/energyconsumption/daily`
Get the daily energy consumption of the appliance.
This request requires two query parameters, `startDate` and `endDate`, which should contain an ISO-8601 timestamp, e.g. `2023-01-03 00:00:00.000Z`.

Response:
```json
{
  "startDateTimeUsed": "2023-01-03T00:00:00+00:00",
  "endDateTimeUsed": "2023-02-13T00:00:00+00:00",
  "data": [
    {
      "timeStamp": "2023-01-03T00:00:00+00:00",
      "heatingEnergyConsumed": 3.00,
      "hotWaterEnergyConsumed": 3.00,
      "coolingEnergyConsumed": 0,
      "heatingEnergyDelivered": 0,
      "hotWaterEnergyDelivered": 0,
      "coolingEnergyDelivered": 0
    },
    ...
  ]
}
```

## GET `/appliances/{appliance_id}/energyconsumption/monthly`
Get the monthly energy consumption of the appliance.
See `daily` for the response format.

## GET `/appliances/{appliance_id}/energyconsumption/yearly`
Get the yearly energy consumption of the appliance.
See `daily` for the response format.

## GET and POST `/climate-zones/{climate_zone_id}/heating-curve`
GET returns `slope`, `baseSetpoint`, `maxFlowTemperature` and the minimum, maximum and increment of the first two.

POST request:
```json
{
  "slope": 0.7,
  "baseSetpoint": 20.0
}
```

## GET and PUT `/climate-zones/{climate_zone_id}/activities`
The temperatures the time programs use. PUT replaces the full list.

```json
[
  {
    "activityNumber": 1,
    "type": "Heating",
    "name": "Sleep",
    "temperature": 16.0
  }
]
```

## GET and PUT `/climate-zones/{climate_zone_id}/time-programs/{heating|cooling}/{number}`
Heating has programs 1-3, cooling only 1. PUT replaces all switch points.

```json
{
  "switchPoints": [
    {"day": 0, "time": "06:00", "activity": 2, "customValue": null}
  ]
}
```

## GET and PUT `/hot-water-zones/{hot_water_zone_id}/time-programs/1`
```json
{
  "switchPoints": [
    {"day": 0, "time": "06:00", "comfortActive": true}
  ]
}
```

## POST `/appliances/{appliance_id}/operatingmode`
`Off`, `AutomaticHeating`, `AutomaticCoolingHeating` or `ForcedCooling`.

```json
{
  "operatingMode": "Off"
}
```

## POST `/appliances/{appliance_id}/preheat`
List every climate zone of the appliance.

```json
{
  "climateZones": [
    {"climateZoneId": "<climate zone uuid>", "preHeatEnabled": true}
  ]
}
```

## POST `/appliances/{appliance_id}/holidayschedule`
The cloud keeps whole dates. A start and end in the past clear the holiday.

```json
{
  "holidayModeStartTime": "2026-12-20T00:00:00Z",
  "holidayModeEndTime": "2026-12-27T22:00:00Z"
}
```

## GET `/appliances/{appliance_id}/technicaldetails`
Appliance name and the gateways with their hardware and software versions.

## GET `/appliances/{appliance_id}/activeerrors`
List of active fault codes, empty when there are none.

## POST `/homes/signalr/negotiate`
No request body. Returns `url` and `accessToken` for an Azure SignalR connection that sends `newMessage` when an appliance changes.
