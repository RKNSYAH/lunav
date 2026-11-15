import os
import unittest
from unittest.mock import Mock, patch

import requests

from weather import MODEL, PARAMETERS, get_launch_weather


class LaunchWeatherTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "METEOMATICS_USERNAME": "test-user", "METEOMATICS_PASSWORD": "test-password",
            "LAUNCH_WEATHER_MAX_WIND_M_S": "10", "LAUNCH_WEATHER_MAX_GUST_M_S": "15",
            "LAUNCH_WEATHER_MAX_PRECIP_MM_1H": "1",
        }, clear=True))
        self.session = self.enterContext(patch("weather.requests.Session"))
        self.client = self.session.return_value.__enter__.return_value
        self.time = "2026-11-15T12:00:00.0"
        self.date = "2026-11-15T12:00:00Z"
        self.range_response = Mock(text="parameter;min_date;max_date\n" + "\n".join(
            f"{parameter};2026-11-15T00:00:00Z;2026-11-20T00:00:00Z"
            for parameter in PARAMETERS
        ))

    def payload(self, values=(4, 6, 0, 20), date=None):
        return {"status": "OK", "data": [
            {"parameter": parameter, "coordinates": [{"lat": 28.5, "lon": -80.6, "dates": [
                {"date": date or self.date, "value": value}
            ]}]}
            for parameter, value in zip(PARAMETERS, values)
        ]}

    def fetch(self, payload=None, times=None):
        self.client.get.side_effect = [
            self.range_response, Mock(json=Mock(return_value=payload or self.payload()))
        ]
        return get_launch_weather(times or [self.time], 28.5, -80.6)

    def test_batches_deduplicates_and_matches_utc_instead_of_response_order(self):
        second = "2026-11-15T12:30:00Z"
        payload = self.payload(date="2026-11-15T13:00:00+01:00")
        for parameter in payload["data"]:
            parameter["coordinates"][0]["dates"].insert(0, {"date": second, "value": 0})
        results = self.fetch(payload, [self.time, self.time, second])
        self.assertEqual(len(results), 2)
        self.assertEqual(results[self.time]["status"], "within_limits")
        self.assertEqual(results[self.time]["readings"]["wind_m_s"], 4)
        self.assertEqual(results[second]["readings"]["wind_m_s"], 0)
        self.assertTrue(results[self.time]["fetched_at"].endswith("Z"))
        self.assertEqual(self.client.auth, ("test-user", "test-password"))
        self.assertEqual(self.client.get.call_count, 2)
        request = self.client.get.call_args
        self.assertEqual(request.kwargs, {"params": {"source": MODEL}, "timeout": (3, 10)})
        self.assertIn("12:00:00Z,2026-11-15T12:30:00Z", request.args[0])
        self.assertIn("/28.5,-80.6/json", request.args[0])
        self.assertNotIn("test-password", request.args[0])

    def test_exceedances_and_exact_limits(self):
        for values, status in (((10, 15, 1, -10), "within_limits"), ((11, 16, 2, 20), "delay_risk")):
            with self.subTest(values=values):
                result = self.fetch(self.payload(values))[self.time]
                self.assertEqual(result["status"], status)
                if status == "delay_risk":
                    self.assertEqual(len(result["reasons"]), 3)
                    self.assertIn("exceeds configured limit", result["reasons"][0])

    def test_outside_forecast_horizon_never_queries_forecast(self):
        self.client.get.return_value = self.range_response
        time = "2026-12-01T00:00:00Z"
        result = get_launch_weather([time], 28.5, -80.6)[time]
        self.assertEqual(result["status"], "not_assessed")
        self.assertIn("Forecast not available", result["reasons"][0])
        self.assertEqual(self.client.get.call_count, 1)

    def test_missing_credentials_and_empty_candidates_do_not_call_provider(self):
        self.assertEqual(get_launch_weather([], 0, 0), {})
        os.environ.pop("METEOMATICS_PASSWORD")
        self.assertEqual(get_launch_weather([self.time], 0, 0)[self.time]["status"], "not_assessed")
        self.session.assert_not_called()

    def test_invalid_or_missing_limits_still_return_readings_without_assessment(self):
        for invalid in ("", "nan", "inf", "-1", "not a number"):
            with self.subTest(invalid=invalid):
                os.environ["LAUNCH_WEATHER_MAX_WIND_M_S"] = invalid
                result = self.fetch()[self.time]
                self.assertEqual(result["status"], "not_assessed")
                self.assertEqual(result["readings"]["temperature_c"], 20)
        os.environ.pop("LAUNCH_WEATHER_MAX_WIND_M_S")
        self.assertEqual(self.fetch()[self.time]["status"], "not_assessed")

    def test_invalid_missing_and_reserved_values_never_become_favorable(self):
        for invalid in (-999, -888, -777, -666, float("nan"), float("inf"), None, "0", False, -1):
            with self.subTest(invalid=invalid):
                result = self.fetch(self.payload((invalid, 6, 0, 20)))[self.time]
                self.assertEqual(result["status"], "not_assessed")
                self.assertIsNone(result["readings"]["wind_m_s"])
        payload = self.payload()
        payload["data"].pop()
        self.assertEqual(self.fetch(payload)[self.time]["status"], "not_assessed")
        result = self.fetch(self.payload((None, 16, 0, 20)))[self.time]
        self.assertEqual(result["status"], "delay_risk")

    def test_wrong_location_and_missing_time_are_not_assessed(self):
        payload = self.payload()
        payload["data"][0]["coordinates"][0]["lat"] = 0
        self.assertEqual(self.fetch(payload)[self.time]["status"], "not_assessed")
        self.assertEqual(self.fetch(self.payload(date="2026-11-16T12:00:00Z"))[self.time]["status"], "not_assessed")

    def test_failures_are_isolated_and_do_not_expose_provider_details(self):
        for error in (requests.Timeout("secret"), requests.HTTPError("secret"), ValueError("secret")):
            for stage in (0, 1):
                with self.subTest(error=error, stage=stage):
                    self.client.get.side_effect = ([self.range_response] if stage else []) + [error]
                    result = get_launch_weather([self.time], 0, 0)[self.time]
                    self.assertEqual(result["status"], "not_assessed")
                    self.assertIn("service unavailable", result["reasons"][0])
                    self.assertNotIn("secret", str(result))
        for payload in ({"status": "ERROR"}, {"status": "OK", "data": None}, {"status": "OK", "data": [{}]}):
            self.assertEqual(self.fetch(payload)[self.time]["status"], "not_assessed")

    def test_batches_are_bounded_and_preserve_success_before_later_failure(self):
        from datetime import datetime, timedelta

        times = [(datetime(2026, 11, 15) + timedelta(minutes=30 * i)).isoformat() for i in range(49)]
        payload = self.payload(date=times[0] + "Z")
        self.client.get.side_effect = [self.range_response, Mock(json=Mock(return_value=payload)), requests.Timeout()]
        results = get_launch_weather(times, 28.5, -80.6)
        self.assertEqual(results[times[0]]["status"], "within_limits")
        self.assertEqual(results[times[-1]]["status"], "not_assessed")
        self.assertEqual(self.client.get.call_count, 3)
        dates = self.client.get.call_args_list[1].args[0].split("/")[3].split(",")
        self.assertEqual(len(dates), 48)


if __name__ == "__main__":
    unittest.main()
