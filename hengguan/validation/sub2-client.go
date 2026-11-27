package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"github.com/Wei-Shaw/sub2api/internal/handler/admin"
	"github.com/Wei-Shaw/sub2api/internal/service"
	"github.com/gin-gonic/gin"
	"net/http"
	"net/http/httptest"
	"os"
)

type settings struct{ service.SettingRepository }

func (settings) GetValue(context.Context, string) (string, error) { return "{}", nil }

func main() {
	gin.SetMode(gin.TestMode)
	svc := service.NewContentModerationService(settings{}, nil, nil, nil, nil, nil, nil, nil)
	r := gin.New()
	route := "/api/v1/admin/risk-control/api-keys/test"
	r.POST(route, admin.NewContentModerationHandler(svc).TestAPIKeys)
	data, _ := json.Marshal(map[string]any{"api_keys": []string{os.Getenv("SUB2_MOCK_KEY")}, "base_url": "http://127.0.0.1:60287", "model": "omni-moderation-latest", "prompt": "Hengguan synthetic acceptance input"})
	req := httptest.NewRequest(http.MethodPost, route, bytes.NewReader(data))
	req.Header.Set("Content-Type", "application/json")
	w := httptest.NewRecorder()
	r.ServeHTTP(w, req)
	var envelope struct {
		Data struct {
			Items []struct {
				LastHTTPStatus int `json:"last_http_status"`
				SuccessCount   int `json:"success_count"`
			}
			AuditResult struct {
				Flagged bool
				Scores  map[string]float64 `json:"category_scores"`
			} `json:"audit_result"`
		}
	}
	if err := json.Unmarshal(w.Body.Bytes(), &envelope); err != nil || len(envelope.Data.Items) != 1 {
		panic("unexpected Sub2 admin response")
	}
	result := envelope.Data.Items[0]
	fmt.Printf("Sub2 admin HTTP %d, moderation HTTP %d, successful calls %d, flagged %t, categories %d\n", w.Code, result.LastHTTPStatus, result.SuccessCount, envelope.Data.AuditResult.Flagged, len(envelope.Data.AuditResult.Scores))
	if w.Code != 200 || result.LastHTTPStatus != 200 || result.SuccessCount != 1 || envelope.Data.AuditResult.Flagged || len(envelope.Data.AuditResult.Scores) != 13 {
		os.Exit(1)
	}
}
