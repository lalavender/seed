package ui

import (
	"context"
	"fmt"
	"strconv"
	"strings"

	"github.com/egoist/mygo"

	"seed-desktop/internal/session"
	"seed-desktop/internal/ui/settings"
)

// settingsClient 返回设置页可用的 RPC 客户端：优先工作区预览客户端，其次当前会话或任意已附着会话。
func (a *app) settingsClient() session.Client {
	if a.preview != nil && a.previewWorkspace == a.currentWorkspace() {
		return a.preview
	}
	if c := a.current(); c != nil && c.client != nil {
		return c.client
	}
	for _, c := range a.attachedChats() {
		if c.client != nil {
			return c.client
		}
	}
	return nil
}

// effectiveCatalog 返回已加载目录；没有 RPC 客户端时退回会话已知模型。
func (a *app) effectiveCatalog() session.ModelCatalog {
	if a.modelCatalogLoaded {
		return a.modelCatalog
	}
	return a.fallbackCatalog()
}

// fallbackCatalog 只用当前会话或最近快照里的模型，不虚构内置模型。
func (a *app) fallbackCatalog() session.ModelCatalog {
	c := a.current()
	var models []session.Model
	if c != nil && len(c.models) > 0 {
		models = c.models
	} else {
		models = a.knownModels
	}
	catalog := session.ModelCatalog{
		Models:    make([]session.ModelInfo, 0, len(models)),
		Providers: make([]session.ProviderInfo, 0),
	}
	seen := map[string]bool{}
	for _, model := range models {
		name := model.Name
		if name == "" {
			name = model.ID
		}
		catalog.Models = append(catalog.Models, session.ModelInfo{
			Provider:   model.Provider,
			ID:         model.ID,
			Name:       name,
			BuiltIn:    false,
			Configured: true,
		})
		if seen[model.Provider] {
			continue
		}
		seen[model.Provider] = true
		catalog.Providers = append(catalog.Providers, session.ProviderInfo{
			ID:         model.Provider,
			Name:       model.Provider,
			BuiltIn:    false,
			Configured: true,
			Source:     "session",
		})
	}
	return catalog
}

// nextModelCatalogGen 开始一次目录请求；较旧的响应不会再覆盖状态。
func (a *app) nextModelCatalogGen() uint64 {
	a.modelCatalogGen++
	return a.modelCatalogGen
}

// loadModelCatalog 异步读取目录；没有窗口时同步完成，便于界面测试。
func (a *app) loadModelCatalog() {
	client := a.settingsClient()
	gen := a.nextModelCatalogGen()
	a.modelCatalogError = ""
	if client == nil {
		a.modelCatalogLoading = false
		a.modelCatalogLoaded = false
		a.modelCatalog = session.ModelCatalog{}
		a.refresh()
		return
	}
	a.modelCatalogLoading = true
	a.refresh()
	if a.win == nil {
		catalog, err := client.GetModelCatalog(context.Background())
		a.applyModelCatalog(gen, catalog, err)
		return
	}
	go func() {
		catalog, err := client.GetModelCatalog(context.Background())
		a.update(func() {
			a.applyModelCatalog(gen, catalog, err)
		})
	}()
}

// applyModelCatalog 应用最新一次目录请求的结果。
func (a *app) applyModelCatalog(gen uint64, catalog session.ModelCatalog, err error) {
	if gen != a.modelCatalogGen {
		return
	}
	a.modelCatalogLoading = false
	if err != nil {
		a.modelCatalogError = "模型目录读取失败：" + err.Error()
		a.refresh()
		return
	}
	a.setModelCatalog(catalog)
	a.refresh()
}

// setModelCatalog 记录成功加载或变更返回的目录。
func (a *app) setModelCatalog(catalog session.ModelCatalog) {
	a.modelCatalog = catalog
	a.modelCatalogLoaded = true
	if catalog.Error != "" {
		a.modelCatalogError = "模型目录读取失败：" + catalog.Error
	} else {
		a.modelCatalogError = ""
	}
}

// settingsThinking 保存思考强度偏好；当前模型立即下发到会话。
func (a *app) settingsThinking(provider, id, level string) {
	if level == "" {
		return
	}
	if c := a.current(); c != nil {
		if current, ok := a.currentModel(c); ok &&
			current.Provider == provider && current.ID == id {
			a.setThinking(c, level)
			return
		}
	}
	a.rememberThinking(session.Model{Provider: provider, ID: id}, level)
	a.refresh()
}

// selectCatalogModel 按 provider/id 切换模型；目录里的模型可能还没进会话模型列表。
func (a *app) selectCatalogModel(provider, id, name string) {
	c := a.current()
	if c == nil || provider == "" || id == "" {
		return
	}
	if current, ok := a.currentModel(c); ok && current.Provider == provider && current.ID == id {
		return
	}
	index := modelIndexOf(c.models, provider, id)
	if index < 0 {
		if len(c.models) == 0 && len(a.knownModels) > 0 {
			c.models = append([]session.Model(nil), a.knownModels...)
		}
		index = modelIndexOf(c.models, provider, id)
	}
	if index < 0 {
		c.models = append(c.models, session.Model{Provider: provider, ID: id, Name: name})
		index = len(c.models) - 1
	}
	a.setModel(c, index)
}

// addCustomModel 打开空白的自定义模型表单。
func (a *app) addCustomModel() {
	api := "openai-completions"
	if len(settings.CustomAPIs) > 0 {
		api = settings.CustomAPIs[0]
	}
	a.modelForm = settings.CustomForm{API: api}
	a.modelFormOpen = true
	a.modelFormBusy = false
	a.modelFormTesting = false
	a.modelFormError = ""
	a.modelFormResult = nil
	a.refresh()
}

// addCustomModelTo 打开表单并预填已知供应商，模型字段留空。
func (a *app) addCustomModelTo(providerID string) {
	for _, provider := range a.effectiveCatalog().Custom {
		if provider.ID != providerID {
			continue
		}
		api := provider.API
		if api == "" && len(settings.CustomAPIs) > 0 {
			api = settings.CustomAPIs[0]
		}
		a.modelForm = settings.CustomForm{
			ProviderID:   provider.ID,
			ProviderName: provider.Name,
			BaseURL:      provider.BaseURL,
			API:          api,
			HasAPIKey:    provider.HasAPIKey,
		}
		a.modelFormOpen = true
		a.modelFormBusy = false
		a.modelFormTesting = false
		a.modelFormError = ""
		a.modelFormResult = nil
		a.refresh()
		return
	}
	a.addCustomModel()
}

// editCustomModel 用已保存的供应商与模型预填表单；API key 保持空白。
func (a *app) editCustomModel(providerID, modelID string) {
	for _, provider := range a.effectiveCatalog().Custom {
		if provider.ID != providerID {
			continue
		}
		for _, model := range provider.Models {
			if model.ID != modelID {
				continue
			}
			api := provider.API
			if api == "" && len(settings.CustomAPIs) > 0 {
				api = settings.CustomAPIs[0]
			}
			a.modelForm = settings.CustomForm{
				ProviderID:    provider.ID,
				ProviderName:  provider.Name,
				BaseURL:       provider.BaseURL,
				API:           api,
				ModelID:       model.ID,
				ModelName:     model.Name,
				ContextWindow: tokenField(model.ContextWindow),
				MaxTokens:     tokenField(model.MaxTokens),
				Reasoning:     model.Reasoning,
				Editing:       true,
				HasAPIKey:     provider.HasAPIKey,
			}
			a.modelFormOpen = true
			a.modelFormBusy = false
			a.modelFormTesting = false
			a.modelFormError = ""
			a.modelFormResult = nil
			a.refresh()
			return
		}
	}
}

// cancelCustomModel 关闭内联表单。
func (a *app) cancelCustomModel() {
	a.modelFormOpen = false
	a.modelFormBusy = false
	a.modelFormTesting = false
	a.modelFormError = ""
	a.modelFormResult = nil
	a.refresh()
}

// saveCustomModel 校验并保存表单；test 为真时保存后继续测试连接。
func (a *app) saveCustomModel(test bool) {
	if !a.modelFormOpen || a.modelFormBusy || a.modelFormTesting {
		return
	}
	input, err := a.customModelInput()
	if err != nil {
		a.modelFormError = err.Error()
		a.refresh()
		return
	}
	client := a.settingsClient()
	if client == nil {
		a.modelFormError = "会话尚未连接，无法保存自定义模型"
		a.refresh()
		return
	}
	gen := a.nextModelCatalogGen()
	a.modelFormBusy = true
	a.modelFormTesting = false
	a.modelFormError = ""
	a.modelFormResult = nil
	a.refresh()
	if a.win == nil {
		catalog, saveErr := client.SaveCustomModel(context.Background(), input)
		a.applySavedCustomModel(gen, input, test, catalog, saveErr)
		return
	}
	go func() {
		catalog, saveErr := client.SaveCustomModel(context.Background(), input)
		a.update(func() {
			a.applySavedCustomModel(gen, input, test, catalog, saveErr)
		})
	}()
}

// applySavedCustomModel 应用保存结果；保存并测试时保留表单显示测试状态。
func (a *app) applySavedCustomModel(gen uint64, input session.CustomProviderInput, test bool, catalog session.ModelCatalog, err error) {
	if gen != a.modelCatalogGen {
		a.modelFormBusy = false
		return
	}
	a.modelFormBusy = false
	if err != nil {
		a.modelFormError = "保存失败：" + err.Error()
		a.refresh()
		return
	}
	a.setModelCatalog(catalog)
	a.modelFormError = ""
	if c := a.current(); c != nil {
		if current, ok := a.currentModel(c); ok &&
			current.Provider == input.ID && len(input.Models) > 0 &&
			current.ID == input.Models[0].ID {
			if index := modelIndexOf(c.models, current.Provider, current.ID); index >= 0 {
				a.setModel(c, index)
			}
		}
	}
	if test {
		a.startModelTest(input.ID, input.Models[0].ID, true)
		return
	}
	a.modelFormOpen = false
	a.modelFormResult = nil
	a.refresh()
}

// customModelInput 把表单转换为保存请求；空 API key 表示沿用已保存值。
func (a *app) customModelInput() (session.CustomProviderInput, error) {
	form := &a.modelForm
	form.ProviderID = strings.TrimSpace(form.ProviderID)
	form.ProviderName = strings.TrimSpace(form.ProviderName)
	form.BaseURL = strings.TrimSpace(form.BaseURL)
	form.API = strings.TrimSpace(form.API)
	form.APIKey = strings.TrimSpace(form.APIKey)
	form.ModelID = strings.TrimSpace(form.ModelID)
	form.ModelName = strings.TrimSpace(form.ModelName)
	required := []struct {
		label string
		value string
	}{
		{"供应商 ID", form.ProviderID},
		{"显示名称", form.ProviderName},
		{"Base URL", form.BaseURL},
		{"API 协议", form.API},
		{"模型 ID", form.ModelID},
		{"模型名称", form.ModelName},
	}
	for _, field := range required {
		if field.value == "" {
			return session.CustomProviderInput{}, fmt.Errorf("请填写%s", field.label)
		}
	}
	contextWindow, err := parseModelTokens(form.ContextWindow, "上下文窗口")
	if err != nil {
		return session.CustomProviderInput{}, err
	}
	maxTokens, err := parseModelTokens(form.MaxTokens, "最大输出 tokens")
	if err != nil {
		return session.CustomProviderInput{}, err
	}
	return session.CustomProviderInput{
		ID:      form.ProviderID,
		Name:    form.ProviderName,
		BaseURL: form.BaseURL,
		API:     form.API,
		APIKey:  form.APIKey,
		Models: []session.CustomModelInfo{{
			ID:            form.ModelID,
			Name:          form.ModelName,
			ContextWindow: contextWindow,
			MaxTokens:     maxTokens,
			Reasoning:     form.Reasoning,
		}},
	}, nil
}

// parseModelTokens 解析可留空的非负整数。
func parseModelTokens(value, label string) (int, error) {
	value = strings.TrimSpace(value)
	if value == "" {
		return 0, nil
	}
	number, err := strconv.Atoi(value)
	if err != nil || number < 0 {
		return 0, fmt.Errorf("%s必须是非负整数", label)
	}
	return number, nil
}

// tokenField 把正整数写回表单；零值留空。
func tokenField(value int) string {
	if value <= 0 {
		return ""
	}
	return strconv.Itoa(value)
}

// testCustomModel 测试自定义供应商下的模型连接。
func (a *app) testCustomModel(provider, modelID string) {
	a.startModelTest(provider, modelID, false)
}

// startModelTest 异步测试模型；同一模型已有测试在途时忽略重复点击。
func (a *app) startModelTest(provider, modelID string, form bool) {
	key := modelKey(provider, modelID)
	if a.modelTesting == nil {
		a.modelTesting = map[string]bool{}
	}
	if a.modelTesting[key] {
		return
	}
	client := a.settingsClient()
	if client == nil {
		a.applyModelTest(provider, modelID, form,
			session.ModelTestResult{OK: false, Error: "会话尚未连接，无法测试模型"}, nil)
		return
	}
	a.modelTesting[key] = true
	if form {
		a.modelFormTesting = true
		a.modelFormError = ""
	}
	a.refresh()
	if a.win == nil {
		result, err := client.TestModel(context.Background(), provider, modelID)
		a.applyModelTest(provider, modelID, form, result, err)
		return
	}
	go func() {
		result, err := client.TestModel(context.Background(), provider, modelID)
		a.update(func() {
			a.applyModelTest(provider, modelID, form, result, err)
		})
	}()
}

// applyModelTest 记录测试结果，并在完成后刷新目录。
func (a *app) applyModelTest(provider, modelID string, form bool, result session.ModelTestResult, err error) {
	key := modelKey(provider, modelID)
	if a.modelTesting != nil {
		delete(a.modelTesting, key)
	}
	if err != nil {
		result = session.ModelTestResult{OK: false, Error: err.Error()}
	}
	if !result.OK && result.Error == "" {
		result.Error = "连接失败"
	}
	if a.modelTestResults == nil {
		a.modelTestResults = map[string]session.ModelTestResult{}
	}
	a.modelTestResults[key] = result
	if form {
		copy := result
		a.modelFormTesting = false
		a.modelFormResult = &copy
	}
	a.refresh()
	a.loadModelCatalog()
}

// deleteCustomProvider 通过原生对话框确认后删除自定义供应商。
func (a *app) deleteCustomProvider(providerID string) {
	if a.modelFormBusy || a.modelFormTesting {
		return
	}
	if a.providerInUse(providerID) {
		a.modelCatalogError = "有会话正在使用该供应商，请先切换模型"
		a.refresh()
		return
	}
	name := providerID
	for _, provider := range a.effectiveCatalog().Custom {
		if provider.ID == providerID {
			if provider.Name != "" {
				name = provider.Name
			}
			break
		}
	}
	result, err := a.confirm(mygo.MessageOptions{
		Parent:             a.win,
		Title:              "删除自定义供应商",
		Message:            "确定删除「" + name + "」？该供应商下的模型会一起移除。",
		Buttons:            []string{"取消", "删除"},
		DefaultButton:      0,
		CancelButton:       0,
		DestructiveButtons: []int{1},
	})
	if err != nil || result.Button != 1 {
		return
	}
	client := a.settingsClient()
	if client == nil {
		a.modelCatalogError = "会话尚未连接，无法删除自定义供应商"
		a.refresh()
		return
	}
	gen := a.nextModelCatalogGen()
	a.modelCatalogLoading = true
	a.refresh()
	if a.win == nil {
		catalog, deleteErr := client.DeleteCustomProvider(context.Background(), providerID)
		a.applyDeletedCustomProvider(gen, providerID, catalog, deleteErr)
		return
	}
	go func() {
		catalog, deleteErr := client.DeleteCustomProvider(context.Background(), providerID)
		a.update(func() {
			a.applyDeletedCustomProvider(gen, providerID, catalog, deleteErr)
		})
	}()
}

// applyDeletedCustomProvider 应用删除结果，并关闭指向它的表单。
func (a *app) applyDeletedCustomProvider(gen uint64, providerID string, catalog session.ModelCatalog, err error) {
	if gen != a.modelCatalogGen {
		return
	}
	a.modelCatalogLoading = false
	if err != nil {
		a.modelCatalogError = "删除失败：" + err.Error()
		a.refresh()
		return
	}
	a.setModelCatalog(catalog)
	a.removeProviderModels(providerID)
	if a.modelCatalogProvider == providerID {
		a.modelCatalogProvider = ""
	}
	if a.modelFormOpen && a.modelForm.ProviderID == providerID {
		a.modelFormOpen = false
		a.modelFormResult = nil
	}
	a.refresh()
}

// providerInUse 报告是否有打开中的会话正在使用该供应商。
func (a *app) providerInUse(providerID string) bool {
	chats := append([]*chat(nil), a.chats...)
	if a.pending != nil {
		chats = append(chats, a.pending)
	}
	for _, c := range chats {
		if current, ok := a.currentModel(c); ok && current.Provider == providerID {
			return true
		}
	}
	return false
}

// removeProviderModels 从所有会话与已知模型里移除已删除供应商的模型。
func (a *app) removeProviderModels(providerID string) {
	a.knownModels = filterProviderModels(a.knownModels, providerID)
	if a.pending != nil {
		a.removeProviderFromChat(a.pending, providerID)
	}
	for _, c := range a.chats {
		a.removeProviderFromChat(c, providerID)
	}
}

// removeProviderFromChat 清理一个会话的模型列表并保持当前模型下标有效。
func (a *app) removeProviderFromChat(c *chat, providerID string) {
	if c == nil {
		return
	}
	current, hasCurrent := a.currentModel(c)
	c.models = filterProviderModels(c.models, providerID)
	if !hasCurrent {
		return
	}
	if index := modelIndexOf(c.models, current.Provider, current.ID); index >= 0 {
		c.model = index
		return
	}
	c.model = 0
}

// filterProviderModels 返回不含指定供应商的模型副本。
func filterProviderModels(models []session.Model, providerID string) []session.Model {
	filtered := make([]session.Model, 0, len(models))
	for _, model := range models {
		if model.Provider == providerID {
			continue
		}
		filtered = append(filtered, model)
	}
	return filtered
}

// confirm 包装原生确认对话框，测试可以替换。
func (a *app) confirm(options mygo.MessageOptions) (mygo.MessageResult, error) {
	if a.confirmMessage != nil {
		return a.confirmMessage(options)
	}
	return mygo.Dialog.Message(options)
}
