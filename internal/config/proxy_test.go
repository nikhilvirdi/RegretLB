package config

import (
	"log/slog"
	"math"
	"reflect"
	"strings"
	"testing"
	"time"
)

func TestLoadProxy(t *testing.T) {
	tests := []struct {
		name string
		env  map[string]string
		want ProxyConfig
	}{
		{
			name: "defaults",
			want: ProxyConfig{
				Config:                Config{LogLevel: slog.LevelInfo, LogFormat: LogJSON},
				ListenAddr:            ":8080",
				ShutdownTimeout:       15 * time.Second,
				DialTimeout:           3 * time.Second,
				ResponseHeaderTimeout: 30 * time.Second,
				Policy:                PolicyFirstEligible,
				P2CSeed:               1,
				PeakEWMADecay:         10 * time.Second,
				PeakEWMAInitialRTT:    10 * time.Millisecond,
				MABLatencyScale:       100 * time.Millisecond,
				MABSWWindow:           1000,
				MABDiscountFactor:     0.99,
				MABPendingPenalty:     0.05,
				HealthCheck: HealthCheckConfig{
					Enabled: true, Interval: 5 * time.Second, Timeout: 2 * time.Second,
					FailureThreshold: 2, RecoveryThreshold: 2,
				},
			},
		},
		{
			name: "custom settings",
			env: map[string]string{
				"REGRETLB_PROXY_LISTEN_ADDR":               "[::1]:0",
				"REGRETLB_PROXY_SHUTDOWN_TIMEOUT":          "250ms",
				"REGRETLB_PROXY_DIAL_TIMEOUT":              "750ms",
				"REGRETLB_PROXY_RESPONSE_HEADER_TIMEOUT":   "0",
				"REGRETLB_PROXY_POLICY":                    " p2c-peak-ewma ",
				"REGRETLB_PROXY_P2C_SEED":                  " -42 ",
				"REGRETLB_PROXY_PEAK_EWMA_DECAY":           "24h",
				"REGRETLB_PROXY_PEAK_EWMA_INITIAL_RTT":     "1h",
				"REGRETLB_PROXY_MAB_LATENCY_SCALE":         "250ms",
				"REGRETLB_PROXY_MAB_SW_WINDOW":             " 64 ",
				"REGRETLB_PROXY_MAB_DISCOUNT_FACTOR":       " 0.95 ",
				"REGRETLB_PROXY_MAB_PENDING_PENALTY":       " 0.125 ",
				"REGRETLB_LOG_LEVEL":                       "debug",
				"REGRETLB_LOG_FORMAT":                      "text",
				"REGRETLB_PROXY_HEALTH_CHECK_ENABLED":      "false",
				"REGRETLB_PROXY_HEALTH_CHECK_INTERVAL":     "150ms",
				"REGRETLB_PROXY_HEALTH_CHECK_TIMEOUT":      "40ms",
				"REGRETLB_PROXY_HEALTH_FAILURE_THRESHOLD":  "3",
				"REGRETLB_PROXY_HEALTH_RECOVERY_THRESHOLD": "4",
			},
			want: ProxyConfig{
				Config:                Config{LogLevel: slog.LevelDebug, LogFormat: LogText},
				ListenAddr:            "[::1]:0",
				ShutdownTimeout:       250 * time.Millisecond,
				DialTimeout:           750 * time.Millisecond,
				ResponseHeaderTimeout: 0,
				Policy:                PolicyP2CPeakEWMA,
				P2CSeed:               -42,
				PeakEWMADecay:         24 * time.Hour,
				PeakEWMAInitialRTT:    time.Hour,
				MABLatencyScale:       250 * time.Millisecond,
				MABSWWindow:           64,
				MABDiscountFactor:     0.95,
				MABPendingPenalty:     0.125,
				HealthCheck: HealthCheckConfig{
					Enabled: false, Interval: 150 * time.Millisecond, Timeout: 40 * time.Millisecond,
					FailureThreshold: 3, RecoveryThreshold: 4,
				},
			},
		},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			got, err := LoadProxy(func(key string) (string, bool) {
				value, ok := tt.env[key]
				return value, ok
			})
			if err != nil || !reflect.DeepEqual(got, tt.want) {
				t.Fatalf("LoadProxy() = %+v, %v, want %+v", got, err, tt.want)
			}
		})
	}
}

func TestLoadProxyInvalid(t *testing.T) {
	tests := []struct {
		key   string
		value string
	}{
		{"REGRETLB_PROXY_LISTEN_ADDR", ""},
		{"REGRETLB_PROXY_LISTEN_ADDR", "localhost"},
		{"REGRETLB_PROXY_LISTEN_ADDR", "::1:8080"},
		{"REGRETLB_PROXY_LISTEN_ADDR", "bad host:80"},
		{"REGRETLB_PROXY_LISTEN_ADDR", "localhost:"},
		{"REGRETLB_PROXY_LISTEN_ADDR", ":http"},
		{"REGRETLB_PROXY_LISTEN_ADDR", ":-1"},
		{"REGRETLB_PROXY_LISTEN_ADDR", ":65536"},
		{"REGRETLB_PROXY_SHUTDOWN_TIMEOUT", ""},
		{"REGRETLB_PROXY_SHUTDOWN_TIMEOUT", "15"},
		{"REGRETLB_PROXY_SHUTDOWN_TIMEOUT", "0s"},
		{"REGRETLB_PROXY_SHUTDOWN_TIMEOUT", "-1s"},
		{"REGRETLB_PROXY_DIAL_TIMEOUT", ""},
		{"REGRETLB_PROXY_DIAL_TIMEOUT", "3"},
		{"REGRETLB_PROXY_DIAL_TIMEOUT", "0"},
		{"REGRETLB_PROXY_DIAL_TIMEOUT", "-1s"},
		{"REGRETLB_PROXY_RESPONSE_HEADER_TIMEOUT", ""},
		{"REGRETLB_PROXY_RESPONSE_HEADER_TIMEOUT", "30"},
		{"REGRETLB_PROXY_RESPONSE_HEADER_TIMEOUT", "-1s"},
		{"REGRETLB_PROXY_POLICY", ""},
		{"REGRETLB_PROXY_POLICY", "  "},
		{"REGRETLB_PROXY_POLICY", "ROUND-ROBIN"},
		{"REGRETLB_PROXY_POLICY", "round_robin"},
		{"REGRETLB_PROXY_POLICY", "least-connections"},
		{"REGRETLB_PROXY_POLICY", "lr"},
		{"REGRETLB_PROXY_POLICY", "UCB1"},
		{"REGRETLB_PROXY_MAB_LATENCY_SCALE", ""},
		{"REGRETLB_PROXY_BANDIT_TRACE", "on"},
		{"REGRETLB_PROXY_BANDIT_TRACE", "true"},
		{"REGRETLB_PROXY_MAB_LATENCY_SCALE", "fast"},
		{"REGRETLB_PROXY_MAB_LATENCY_SCALE", "0s"},
		{"REGRETLB_PROXY_MAB_LATENCY_SCALE", "-1ms"},
		{"REGRETLB_PROXY_MAB_LATENCY_SCALE", "999999999999h"},
		{"REGRETLB_PROXY_MAB_SW_WINDOW", ""},
		{"REGRETLB_PROXY_MAB_SW_WINDOW", "0"},
		{"REGRETLB_PROXY_MAB_SW_WINDOW", "-3"},
		{"REGRETLB_PROXY_MAB_SW_WINDOW", "3.5"},
		{"REGRETLB_PROXY_MAB_SW_WINDOW", "999999999999999999999"},
		{"REGRETLB_PROXY_MAB_DISCOUNT_FACTOR", ""},
		{"REGRETLB_PROXY_MAB_PENDING_PENALTY", ""},
		{"REGRETLB_PROXY_MAB_PENDING_PENALTY", "-0.05"},
		{"REGRETLB_PROXY_MAB_PENDING_PENALTY", "NaN"},
		{"REGRETLB_PROXY_MAB_PENDING_PENALTY", "+Inf"},
		{"REGRETLB_PROXY_MAB_PENDING_PENALTY", "-Inf"},
		{"REGRETLB_PROXY_MAB_PENDING_PENALTY", "fast"},
		{"REGRETLB_PROXY_MAB_PENDING_PENALTY", "1e999"},
		{"REGRETLB_PROXY_MAB_DISCOUNT_FACTOR", "fast"},
		{"REGRETLB_PROXY_MAB_DISCOUNT_FACTOR", "0"},
		{"REGRETLB_PROXY_MAB_DISCOUNT_FACTOR", "-0.1"},
		{"REGRETLB_PROXY_MAB_DISCOUNT_FACTOR", "1"},
		{"REGRETLB_PROXY_MAB_DISCOUNT_FACTOR", "1.1"},
		{"REGRETLB_PROXY_MAB_DISCOUNT_FACTOR", "NaN"},
		{"REGRETLB_PROXY_MAB_DISCOUNT_FACTOR", "+Inf"},
		{"REGRETLB_PROXY_MAB_DISCOUNT_FACTOR", "-Inf"},
		{"REGRETLB_PROXY_MAB_DISCOUNT_FACTOR", "1e-600"},
		{"REGRETLB_PROXY_MAB_DISCOUNT_FACTOR", "0.99999999999999999999"},
		{"REGRETLB_PROXY_P2C_SEED", ""},
		{"REGRETLB_PROXY_P2C_SEED", "1.5"},
		{"REGRETLB_PROXY_P2C_SEED", "9223372036854775808"},
		{"REGRETLB_PROXY_P2C_SEED", "-9223372036854775809"},
		{"REGRETLB_PROXY_PEAK_EWMA_DECAY", "10"},
		{"REGRETLB_PROXY_PEAK_EWMA_DECAY", "0s"},
		{"REGRETLB_PROXY_PEAK_EWMA_DECAY", "-1s"},
		{"REGRETLB_PROXY_PEAK_EWMA_DECAY", "24h1ns"},
		{"REGRETLB_PROXY_PEAK_EWMA_INITIAL_RTT", "10"},
		{"REGRETLB_PROXY_PEAK_EWMA_INITIAL_RTT", "0s"},
		{"REGRETLB_PROXY_PEAK_EWMA_INITIAL_RTT", "-1ms"},
		{"REGRETLB_PROXY_PEAK_EWMA_INITIAL_RTT", "1h1ns"},
		{"REGRETLB_PROXY_HEALTH_CHECK_ENABLED", "maybe"},
		{"REGRETLB_PROXY_HEALTH_CHECK_INTERVAL", "fast"},
		{"REGRETLB_PROXY_HEALTH_CHECK_INTERVAL", "0"},
		{"REGRETLB_PROXY_HEALTH_CHECK_INTERVAL", "-1s"},
		{"REGRETLB_PROXY_HEALTH_CHECK_TIMEOUT", "fast"},
		{"REGRETLB_PROXY_HEALTH_CHECK_TIMEOUT", "0"},
		{"REGRETLB_PROXY_HEALTH_CHECK_TIMEOUT", "-1s"},
		{"REGRETLB_PROXY_HEALTH_CHECK_TIMEOUT", "5s"},
		{"REGRETLB_PROXY_HEALTH_CHECK_TIMEOUT", "6s"},
		{"REGRETLB_PROXY_HEALTH_FAILURE_THRESHOLD", "1.5"},
		{"REGRETLB_PROXY_HEALTH_FAILURE_THRESHOLD", "0"},
		{"REGRETLB_PROXY_HEALTH_FAILURE_THRESHOLD", "-1"},
		{"REGRETLB_PROXY_HEALTH_RECOVERY_THRESHOLD", "many"},
		{"REGRETLB_PROXY_HEALTH_RECOVERY_THRESHOLD", "0"},
		{"REGRETLB_PROXY_HEALTH_RECOVERY_THRESHOLD", "-1"},
		{"REGRETLB_LOG_LEVEL", "trace"},
		{"REGRETLB_LOG_FORMAT", "xml"},
	}
	for _, tt := range tests {
		t.Run(tt.key+"/"+tt.value, func(t *testing.T) {
			_, err := LoadProxy(func(key string) (string, bool) {
				return tt.value, key == tt.key
			})
			if err == nil || !strings.Contains(err.Error(), tt.key) {
				t.Fatalf("LoadProxy() error = %v, want error naming %s", err, tt.key)
			}
		})
	}
}

func TestLoadPendingPenalty(t *testing.T) {
	for _, value := range []string{"0", "-0", "0.05", "2", "1.7976931348623157e308"} {
		t.Run(value, func(t *testing.T) {
			cfg, err := LoadProxy(func(key string) (string, bool) {
				if key == "REGRETLB_PROXY_POLICY" {
					return string(PolicySlidingWindowUCBPending), true
				}
				return value, key == "REGRETLB_PROXY_MAB_PENDING_PENALTY"
			})
			if err != nil || cfg.Policy != PolicySlidingWindowUCBPending || cfg.MABPendingPenalty < 0 ||
				math.IsInf(cfg.MABPendingPenalty, 0) || math.IsNaN(cfg.MABPendingPenalty) {
				t.Fatalf("configuration = %+v, error %v", cfg, err)
			}
			if (value == "0" || value == "-0") && cfg.MABPendingPenalty != 0 {
				t.Fatal("zero penalty was replaced by the default")
			}
		})
	}
}

func TestLoadIgnoresProxySettings(t *testing.T) {
	cfg, err := Load(func(key string) (string, bool) {
		return "invalid", strings.HasPrefix(key, "REGRETLB_PROXY_")
	})
	want := Config{LogLevel: slog.LevelInfo, LogFormat: LogJSON}
	if err != nil || cfg != want {
		t.Fatalf("Load() = %+v, %v, want %+v", cfg, err, want)
	}
}
