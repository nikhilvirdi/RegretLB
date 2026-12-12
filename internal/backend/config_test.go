package backend

import (
	"log/slog"
	"reflect"
	"strings"
	"testing"
	"time"

	"github.com/nikhilvirdi/regretlb/internal/config"
)

func TestLoadConfigDefaults(t *testing.T) {
	want := Config{
		Config:           config.Config{LogLevel: slog.LevelInfo, LogFormat: config.LogJSON},
		ID:               "backend",
		ListenAddr:       ":8080",
		ShutdownTimeout:  15 * time.Second,
		Workers:          4,
		QueueCapacity:    32,
		ProcessingDelay:  0,
		ProcessingJitter: 0,
		DelaySeed:        1,
		AdminEnabled:     false,
		AdminListenAddr:  "127.0.0.1:9090",
		AdminToken:       "",
	}

	got, err := LoadConfig(func(string) (string, bool) { return "", false })
	if err != nil || !reflect.DeepEqual(got, want) {
		t.Fatalf("LoadConfig() = %+v, %v, want %+v", got, err, want)
	}
}

func TestLoadConfigOverrides(t *testing.T) {
	env := map[string]string{
		"REGRETLB_BACKEND_ID":                "backend-a",
		"REGRETLB_BACKEND_LISTEN_ADDR":       "[::1]:0",
		"REGRETLB_BACKEND_SHUTDOWN_TIMEOUT":  "250ms",
		"REGRETLB_BACKEND_WORKERS":           "8",
		"REGRETLB_BACKEND_QUEUE_CAPACITY":    "64",
		"REGRETLB_BACKEND_PROCESSING_DELAY":  "40ms",
		"REGRETLB_BACKEND_PROCESSING_JITTER": "20ms",
		"REGRETLB_BACKEND_DELAY_SEED":        "42",
		"REGRETLB_BACKEND_ADMIN_ENABLED":     "true",
		"REGRETLB_BACKEND_ADMIN_LISTEN_ADDR": "127.0.0.1:9095",
		"REGRETLB_BACKEND_ADMIN_TOKEN":       "this-is-a-valid-admin-token-1234",
		"REGRETLB_LOG_LEVEL":                 "debug",
		"REGRETLB_LOG_FORMAT":                "text",
	}

	want := Config{
		Config:           config.Config{LogLevel: slog.LevelDebug, LogFormat: config.LogText},
		ID:               "backend-a",
		ListenAddr:       "[::1]:0",
		ShutdownTimeout:  250 * time.Millisecond,
		Workers:          8,
		QueueCapacity:    64,
		ProcessingDelay:  40 * time.Millisecond,
		ProcessingJitter: 20 * time.Millisecond,
		DelaySeed:        42,
		AdminEnabled:     true,
		AdminListenAddr:  "127.0.0.1:9095",
		AdminToken:       "this-is-a-valid-admin-token-1234",
	}

	got, err := LoadConfig(func(key string) (string, bool) {
		value, ok := env[key]
		return value, ok
	})
	if err != nil || !reflect.DeepEqual(got, want) {
		t.Fatalf("LoadConfig() = %+v, %v, want %+v", got, err, want)
	}
}

func TestLoadConfigZeroQueueCapacity(t *testing.T) {
	got, err := LoadConfig(func(key string) (string, bool) {
		if key == "REGRETLB_BACKEND_QUEUE_CAPACITY" {
			return "0", true
		}
		return "", false
	})
	if err != nil {
		t.Fatalf("LoadConfig() error = %v, want nil", err)
	}
	if got.QueueCapacity != 0 {
		t.Fatalf("QueueCapacity = %d, want 0", got.QueueCapacity)
	}
}

func TestLoadConfigInvalid(t *testing.T) {
	tests := []struct {
		key   string
		value string
	}{
		{"REGRETLB_BACKEND_ID", ""},
		{"REGRETLB_BACKEND_ID", "Backend"},
		{"REGRETLB_BACKEND_ID", "1backend"},
		{"REGRETLB_BACKEND_ID", "backend_a"},
		{"REGRETLB_BACKEND_ID", strings.Repeat("a", 64)},
		{"REGRETLB_BACKEND_ID", "-backend"},
		{"REGRETLB_BACKEND_ID", "backend "},
		{"REGRETLB_BACKEND_LISTEN_ADDR", ""},
		{"REGRETLB_BACKEND_LISTEN_ADDR", "localhost"},
		{"REGRETLB_BACKEND_LISTEN_ADDR", "::1:8080"},
		{"REGRETLB_BACKEND_LISTEN_ADDR", "bad host:80"},
		{"REGRETLB_BACKEND_LISTEN_ADDR", "localhost:"},
		{"REGRETLB_BACKEND_LISTEN_ADDR", ":http"},
		{"REGRETLB_BACKEND_LISTEN_ADDR", ":-1"},
		{"REGRETLB_BACKEND_LISTEN_ADDR", ":65536"},
		{"REGRETLB_BACKEND_SHUTDOWN_TIMEOUT", ""},
		{"REGRETLB_BACKEND_SHUTDOWN_TIMEOUT", "15"},
		{"REGRETLB_BACKEND_SHUTDOWN_TIMEOUT", "0s"},
		{"REGRETLB_BACKEND_SHUTDOWN_TIMEOUT", "-1s"},
		{"REGRETLB_BACKEND_WORKERS", ""},
		{"REGRETLB_BACKEND_WORKERS", "0"},
		{"REGRETLB_BACKEND_WORKERS", "-1"},
		{"REGRETLB_BACKEND_WORKERS", "1025"},
		{"REGRETLB_BACKEND_WORKERS", "four"},
		{"REGRETLB_BACKEND_WORKERS", " 4 "},
		{"REGRETLB_BACKEND_QUEUE_CAPACITY", ""},
		{"REGRETLB_BACKEND_QUEUE_CAPACITY", "-1"},
		{"REGRETLB_BACKEND_QUEUE_CAPACITY", "65537"},
		{"REGRETLB_BACKEND_QUEUE_CAPACITY", "thirty-two"},
		{"REGRETLB_BACKEND_QUEUE_CAPACITY", " 0 "},
		{"REGRETLB_LOG_LEVEL", "trace"},
		{"REGRETLB_LOG_FORMAT", "xml"},
		{"REGRETLB_BACKEND_PROCESSING_DELAY", ""},
		{"REGRETLB_BACKEND_PROCESSING_DELAY", "-1ms"},
		{"REGRETLB_BACKEND_PROCESSING_DELAY", "5m1s"},
		{"REGRETLB_BACKEND_PROCESSING_DELAY", "invalid"},
		{"REGRETLB_BACKEND_PROCESSING_JITTER", ""},
		{"REGRETLB_BACKEND_PROCESSING_JITTER", "-1ms"},
		{"REGRETLB_BACKEND_PROCESSING_JITTER", "5m1s"},
		{"REGRETLB_BACKEND_PROCESSING_JITTER", "invalid"},
		{"REGRETLB_BACKEND_DELAY_SEED", ""},
		{"REGRETLB_BACKEND_DELAY_SEED", "invalid"},
		{"REGRETLB_BACKEND_DELAY_SEED", "1.5"},
		{"REGRETLB_BACKEND_ADMIN_ENABLED", "invalid"},
		{"REGRETLB_BACKEND_ADMIN_LISTEN_ADDR", ""},
		{"REGRETLB_BACKEND_ADMIN_LISTEN_ADDR", "localhost"},
		{"REGRETLB_BACKEND_ADMIN_LISTEN_ADDR", "::1:9090"},
		{"REGRETLB_BACKEND_ADMIN_LISTEN_ADDR", "bad host:9090"},
		{"REGRETLB_BACKEND_ADMIN_LISTEN_ADDR", ":-1"},
		{"REGRETLB_BACKEND_ADMIN_LISTEN_ADDR", ":65536"},
	}

	for _, tt := range tests {
		t.Run(tt.key+"/"+tt.value, func(t *testing.T) {
			_, err := LoadConfig(func(key string) (string, bool) {
				return tt.value, key == tt.key
			})
			if err == nil || !strings.Contains(err.Error(), tt.key) {
				t.Fatalf("LoadConfig() error = %v, want error naming %s", err, tt.key)
			}
		})
	}
}

func TestLoadConfigDelayVariations(t *testing.T) {
	tests := []struct {
		name       string
		env        map[string]string
		wantDelay  time.Duration
		wantJitter time.Duration
		wantSeed   int64
	}{
		{
			name: "zero delay nonzero jitter",
			env: map[string]string{
				"REGRETLB_BACKEND_PROCESSING_DELAY":  "0s",
				"REGRETLB_BACKEND_PROCESSING_JITTER": "50ms",
			},
			wantDelay:  0,
			wantJitter: 50 * time.Millisecond,
			wantSeed:   1,
		},
		{
			name: "nonzero delay zero jitter",
			env: map[string]string{
				"REGRETLB_BACKEND_PROCESSING_DELAY":  "100ms",
				"REGRETLB_BACKEND_PROCESSING_JITTER": "0s",
			},
			wantDelay:  100 * time.Millisecond,
			wantJitter: 0,
			wantSeed:   1,
		},
		{
			name: "max individual durations",
			env: map[string]string{
				"REGRETLB_BACKEND_PROCESSING_DELAY":  "5m",
				"REGRETLB_BACKEND_PROCESSING_JITTER": "5m",
			},
			wantDelay:  5 * time.Minute,
			wantJitter: 5 * time.Minute,
			wantSeed:   1,
		},
		{
			name: "seed variations",
			env: map[string]string{
				"REGRETLB_BACKEND_DELAY_SEED": "0",
			},
			wantDelay:  0,
			wantJitter: 0,
			wantSeed:   0,
		},
		{
			name: "negative seed",
			env: map[string]string{
				"REGRETLB_BACKEND_DELAY_SEED": "-42",
			},
			wantDelay:  0,
			wantJitter: 0,
			wantSeed:   -42,
		},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			cfg, err := LoadConfig(func(key string) (string, bool) {
				val, ok := tt.env[key]
				return val, ok
			})
			if err != nil {
				t.Fatalf("LoadConfig() unexpected error: %v", err)
			}
			if cfg.ProcessingDelay != tt.wantDelay {
				t.Errorf("ProcessingDelay = %v, want %v", cfg.ProcessingDelay, tt.wantDelay)
			}
			if cfg.ProcessingJitter != tt.wantJitter {
				t.Errorf("ProcessingJitter = %v, want %v", cfg.ProcessingJitter, tt.wantJitter)
			}
			if cfg.DelaySeed != tt.wantSeed {
				t.Errorf("DelaySeed = %v, want %v", cfg.DelaySeed, tt.wantSeed)
			}
		})
	}
}

func TestLoadConfigAdminValidation(t *testing.T) {
	// 1. Admin enabled without token should fail
	_, err := LoadConfig(func(key string) (string, bool) {
		if key == "REGRETLB_BACKEND_ADMIN_ENABLED" {
			return "true", true
		}
		return "", false
	})
	if err == nil || !strings.Contains(err.Error(), "REGRETLB_BACKEND_ADMIN_TOKEN") {
		t.Fatalf("LoadConfig() with enabled admin and no token error = %v, want error naming REGRETLB_BACKEND_ADMIN_TOKEN", err)
	}

	// 2. Admin enabled with short token (< 16 chars) should fail
	_, err = LoadConfig(func(key string) (string, bool) {
		switch key {
		case "REGRETLB_BACKEND_ADMIN_ENABLED":
			return "true", true
		case "REGRETLB_BACKEND_ADMIN_TOKEN":
			return "short-token-15c", true
		}
		return "", false
	})
	if err == nil || !strings.Contains(err.Error(), "REGRETLB_BACKEND_ADMIN_TOKEN") {
		t.Fatalf("LoadConfig() with enabled admin and short token error = %v, want error naming REGRETLB_BACKEND_ADMIN_TOKEN", err)
	}

	// 3. Admin enabled with valid token (>= 16 chars) should succeed
	cfg, err := LoadConfig(func(key string) (string, bool) {
		switch key {
		case "REGRETLB_BACKEND_ADMIN_ENABLED":
			return "true", true
		case "REGRETLB_BACKEND_ADMIN_TOKEN":
			return "valid-token-16chars!", true
		}
		return "", false
	})
	if err != nil {
		t.Fatalf("LoadConfig() with valid token unexpected error: %v", err)
	}
	if !cfg.AdminEnabled || cfg.AdminToken != "valid-token-16chars!" {
		t.Fatalf("unexpected admin config: %+v", cfg)
	}
}

func TestLoadConfigIgnoresProxySettings(t *testing.T) {
	cfg, err := LoadConfig(func(key string) (string, bool) {
		return "invalid", strings.HasPrefix(key, "REGRETLB_PROXY_")
	})
	want := Config{
		Config:           config.Config{LogLevel: slog.LevelInfo, LogFormat: config.LogJSON},
		ID:               "backend",
		ListenAddr:       ":8080",
		ShutdownTimeout:  15 * time.Second,
		Workers:          4,
		QueueCapacity:    32,
		ProcessingDelay:  0,
		ProcessingJitter: 0,
		DelaySeed:        1,
		AdminEnabled:     false,
		AdminListenAddr:  "127.0.0.1:9090",
		AdminToken:       "",
	}
	if err != nil || cfg != want {
		t.Fatalf("LoadConfig() = %+v, %v, want %+v", cfg, err, want)
	}
}
