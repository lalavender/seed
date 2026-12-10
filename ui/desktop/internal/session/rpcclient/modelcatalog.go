package rpcclient

import (
	"context"
	"encoding/json"
	"fmt"
	"time"

	"seed-desktop/internal/rpc"
	"seed-desktop/internal/session"
)

// modelTestTimeout 是测试模型连接的上限；第三方端点可能比普通请求慢。
const modelTestTimeout = 20 * time.Second

// modelCatalogWire 是 get_model_catalog 及自定义模型变更命令的响应数据。
type modelCatalogWire struct {
	Models []struct {
		Provider      string   `json:"provider"`
		ProviderName  string   `json:"providerName"`
		ID            string   `json:"id"`
		Name          string   `json:"name"`
		API           string   `json:"api"`
		BuiltIn       bool     `json:"builtIn"`
		Configured    bool     `json:"configured"`
		Reasoning     bool     `json:"reasoning"`
		Input         []string `json:"input"`
		ContextWindow int      `json:"contextWindow"`
		MaxTokens     int      `json:"maxTokens"`
	} `json:"models"`
	Providers []struct {
		ID         string `json:"id"`
		Name       string `json:"name"`
		BuiltIn    bool   `json:"builtIn"`
		Configured bool   `json:"configured"`
		Source     string `json:"source"`
		Label      string `json:"label"`
	} `json:"providers"`
	Custom []struct {
		ID        string `json:"id"`
		Name      string `json:"name"`
		BaseURL   string `json:"baseUrl"`
		API       string `json:"api"`
		BuiltIn   bool   `json:"builtIn"`
		HasAPIKey bool   `json:"hasApiKey"`
		Models    []struct {
			ID            string   `json:"id"`
			Name          string   `json:"name"`
			ContextWindow int      `json:"contextWindow"`
			MaxTokens     int      `json:"maxTokens"`
			Reasoning     bool     `json:"reasoning"`
			Input         []string `json:"input"`
		} `json:"models"`
	} `json:"custom"`
	Error string `json:"error"`
}

// decodeModelCatalog 把响应数据转换为会话层模型目录；保存/删除响应用 catalog 包一层。
func decodeModelCatalog(resp rpc.Response) (session.ModelCatalog, error) {
	raw := resp.Data
	var envelope struct {
		Catalog json.RawMessage `json:"catalog"`
	}
	if err := json.Unmarshal(raw, &envelope); err != nil {
		return session.ModelCatalog{}, fmt.Errorf("解码模型目录：%w", err)
	}
	if len(envelope.Catalog) > 0 {
		raw = envelope.Catalog
	}
	var wire modelCatalogWire
	if err := json.Unmarshal(raw, &wire); err != nil {
		return session.ModelCatalog{}, fmt.Errorf("解码模型目录：%w", err)
	}
	catalog := session.ModelCatalog{
		Models:    make([]session.ModelInfo, 0, len(wire.Models)),
		Providers: make([]session.ProviderInfo, 0, len(wire.Providers)),
		Custom:    make([]session.CustomProviderInfo, 0, len(wire.Custom)),
		Error:     wire.Error,
	}
	for _, model := range wire.Models {
		catalog.Models = append(catalog.Models, session.ModelInfo{
			Provider:      model.Provider,
			ProviderName:  model.ProviderName,
			ID:            model.ID,
			Name:          model.Name,
			API:           model.API,
			BuiltIn:       model.BuiltIn,
			Configured:    model.Configured,
			Reasoning:     model.Reasoning,
			Input:         append([]string(nil), model.Input...),
			ContextWindow: model.ContextWindow,
			MaxTokens:     model.MaxTokens,
		})
	}
	for _, provider := range wire.Providers {
		catalog.Providers = append(catalog.Providers, session.ProviderInfo{
			ID:         provider.ID,
			Name:       provider.Name,
			BuiltIn:    provider.BuiltIn,
			Configured: provider.Configured,
			Source:     provider.Source,
			Label:      provider.Label,
		})
	}
	for _, provider := range wire.Custom {
		item := session.CustomProviderInfo{
			ID:        provider.ID,
			Name:      provider.Name,
			BaseURL:   provider.BaseURL,
			API:       provider.API,
			BuiltIn:   provider.BuiltIn,
			HasAPIKey: provider.HasAPIKey,
			Models:    make([]session.CustomModelInfo, 0, len(provider.Models)),
		}
		for _, model := range provider.Models {
			item.Models = append(item.Models, session.CustomModelInfo{
				ID:            model.ID,
				Name:          model.Name,
				ContextWindow: model.ContextWindow,
				MaxTokens:     model.MaxTokens,
				Reasoning:     model.Reasoning,
				Input:         append([]string(nil), model.Input...),
			})
		}
		catalog.Custom = append(catalog.Custom, item)
	}
	return catalog, nil
}

// GetModelCatalog 返回内置与自定义模型目录。
func (c *Client) GetModelCatalog(ctx context.Context) (session.ModelCatalog, error) {
	resp, err := c.request(ctx, map[string]any{"type": "get_model_catalog"})
	if err != nil {
		return session.ModelCatalog{}, err
	}
	return decodeModelCatalog(resp)
}

// SaveCustomModel 新增或更新一个自定义供应商下的模型。
func (c *Client) SaveCustomModel(ctx context.Context, provider session.CustomProviderInput) (session.ModelCatalog, error) {
	if len(provider.Models) != 1 {
		return session.ModelCatalog{}, fmt.Errorf("保存自定义模型：需要且只需要一个模型")
	}
	model := provider.Models[0]
	resp, err := c.request(ctx, map[string]any{
		"type": "save_custom_model",
		"provider": map[string]any{
			"id":      provider.ID,
			"name":    provider.Name,
			"baseUrl": provider.BaseURL,
			"api":     provider.API,
			"apiKey":  provider.APIKey,
		},
		"model": map[string]any{
			"id":            model.ID,
			"name":          model.Name,
			"contextWindow": model.ContextWindow,
			"maxTokens":     model.MaxTokens,
			"reasoning":     model.Reasoning,
		},
	})
	if err != nil {
		return session.ModelCatalog{}, err
	}
	return decodeModelCatalog(resp)
}

// DeleteCustomProvider 删除自定义供应商并返回最新目录。
func (c *Client) DeleteCustomProvider(ctx context.Context, providerID string) (session.ModelCatalog, error) {
	resp, err := c.request(ctx, map[string]any{
		"type":     "delete_custom_provider",
		"provider": providerID,
	})
	if err != nil {
		return session.ModelCatalog{}, err
	}
	return decodeModelCatalog(resp)
}

// TestModel 测试已保存模型的连接；第三方端点较慢，使用独立超时。
func (c *Client) TestModel(ctx context.Context, provider, modelID string) (session.ModelTestResult, error) {
	resp, err := c.requestWithTimeout(ctx, map[string]any{
		"type":     "test_model",
		"provider": provider,
		"modelId":  modelID,
	}, modelTestTimeout)
	if err != nil {
		return session.ModelTestResult{}, err
	}
	var data struct {
		OK        bool   `json:"ok"`
		Message   string `json:"message"`
		Error     string `json:"error"`
		Text      string `json:"text"`
		LatencyMS int64  `json:"latencyMs"`
	}
	if err := json.Unmarshal(resp.Data, &data); err != nil {
		return session.ModelTestResult{}, fmt.Errorf("解码模型测试结果：%w", err)
	}
	return session.ModelTestResult{
		OK:        data.OK,
		Message:   data.Message,
		Error:     data.Error,
		Text:      data.Text,
		LatencyMS: data.LatencyMS,
	}, nil
}
