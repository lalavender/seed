"""带可选成员的接口（``ApiKeyAuth``、``OAuthAuth``）是 dataclass，其回调可为空，因为 Python Protocol 无法表达可选成员。所有纯数据形状都是 ``TypedDict``."""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Literal, NotRequired, Required, TypedDict

from ..types import ProviderEnv, ProviderHeaders
from ..utils.abort import AbortSignal


class ModelAuth(TypedDict, total=False):
    """单次模型请求的请求鉴权.

    无法表示为 ``apiKey``、``headers`` 或 ``baseUrl`` 的值是 provider 配置，不是鉴权。
    """

    apiKey: str
    headers: ProviderHeaders
    baseUrl: str


class ApiKeyCredential(TypedDict, total=False):
    """已存 api-key 凭据.

    ``env`` 保存 provider 作用域的环境/配置值，例如 Cloudflare account/gateway id。
    """

    type: Required[Literal["api_key"]]
    key: str
    env: ProviderEnv


class OAuthCredentials(TypedDict):
    """OAuth token 数据。允许额外的 provider 特定键."""

    refresh: str
    access: str
    expires: float


class OAuthCredential(OAuthCredentials):
    """已存的规范 OAuth 凭据."""

    type: Literal["oauth"]


# 每个 provider 一个带类型标记的凭据——即当前 auth.json 的形状。
type Credential = ApiKeyCredential | OAuthCredential


class CredentialInfo(TypedDict):
    """用于账户/状态枚举的非秘密凭据元数据."""

    providerId: str
    type: Literal["api_key", "oauth"]


class AuthOperationOptions(TypedDict, total=False):
    """公开 auth 和凭据操作的可选取消."""

    signal: AbortSignal


type CredentialModifier = Callable[[Credential | None], Awaitable[Credential | None]]


class CredentialStore:
    """应用拥有的凭据存储，按 ``Provider.id`` 键控，每个 provider 一个凭据.

    ``modify`` 是唯一写路径，因此每次变更都是串行化的读-改-写；``Models.getAuth()`` 在 ``modify`` 内执行 OAuth 刷新，使并发请求不会重复刷新已轮换的 token。应用在登录后通过 ``modify(provider.id, ...)`` 持久化凭据。登录/登出编排归应用所有。

    错误语义：``read`` 对缺失条目解析为 ``None``。方法只在存储失败时拒绝；``Models`` 将此类拒绝包装为 code "auth" 的 ``ModelsError``。
    """

    async def read(
        self, provider_id: str, options: AuthOperationOptions | None = None
    ) -> Credential | None:
        raise NotImplementedError

    async def list(
        self, options: AuthOperationOptions | None = None
    ) -> Sequence[CredentialInfo]:
        """Api-key 鉴权：已存 key/provider env 加上环境来源（环境变量、AWS profile、ADC 文件）.

        仅环境来源的 provider 省略 ``login``。
        """
        raise NotImplementedError

    async def modify(
        self,
        provider_id: str,
        fn: CredentialModifier,
        options: AuthOperationOptions | None = None,
    ) -> Credential | None:
        """应用为 ``Models.login`` 提供的上下文."""
        raise NotImplementedError

    async def delete(
        self, provider_id: str, options: AuthOperationOptions | None = None
    ) -> None:
        """OAuth 鉴权.

        ``refresh``/``toAuth`` 拆分让 ``Models`` 拥有加锁刷新模式：``refresh`` 生成凭据，``toAuth`` 从最终存储的凭据推导请求鉴权。
        """
        raise NotImplementedError


class AuthContext:
    """列出已存凭据元数据，不解析或暴露秘密."""

    async def env(self, name: str) -> str | None:
        raise NotImplementedError

    async def file_exists(self, path: str) -> bool:
        """Provider 鉴权。``apiKey``/``oauth`` 至少存在一个."""
        raise NotImplementedError


class AuthResult(TypedDict, total=False):
    """串行化写入——唯一写路径.

    ``fn`` 看到当前凭据；返回新凭据，或 None 保持不变。互斥按 provider id 进行。
    """

    auth: Required[ModelAuth]
    # 从凭据和环境上下文解析出的 provider 作用域环境/配置值。
    # 环境上下文。
    env: ProviderEnv
    # 状态 UI 的人类可读标签："ANTHROPIC_API_KEY"、"OAuth" 等。
    source: str


class AuthCheck(TypedDict, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    source: str
    type: Literal["api_key", "oauth"]


type AuthType = Literal["api_key", "oauth"]

type AuthPrompt = (
    AuthTextPrompt | AuthSecretPrompt | AuthSelectPrompt | AuthManualCodePrompt
)


class AuthPromptOption(TypedDict, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    id: Required[str]
    label: Required[str]
    description: str


class _AuthPromptBase(TypedDict, total=False):
    # 允许流程在带外事件解决步骤时取消待处理提示，
    # 例如 manual_code 提示与回调服务器竞争。
    signal: AbortSignal


class AuthTextPrompt(_AuthPromptBase):  # noqa: D101 - TypedDict 及子类，字段名即文档
    type: Literal["text"]
    message: str
    placeholder: NotRequired[str]


class AuthSecretPrompt(_AuthPromptBase):  # noqa: D101 - TypedDict 及子类，字段名即文档
    type: Literal["secret"]
    message: str
    placeholder: NotRequired[str]


class AuthSelectPrompt(_AuthPromptBase):  # noqa: D101 - TypedDict 及子类，字段名即文档
    type: Literal["select"]
    message: str
    options: list[AuthPromptOption]


class AuthManualCodePrompt(_AuthPromptBase):  # noqa: D101 - TypedDict 及子类，字段名即文档
    type: Literal["manual_code"]
    message: str
    placeholder: NotRequired[str]


class AuthInfoLink(TypedDict, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    url: str
    label: str


class AuthInfoEvent(TypedDict, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    type: Literal["info"]
    message: str
    links: list[AuthInfoLink]


class AuthUrlEvent(TypedDict, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    type: Literal["auth_url"]
    url: Required[str]
    instructions: str


class AuthDeviceCodeEvent(TypedDict):  # noqa: D101 - TypedDict 及子类，字段名即文档
    type: Literal["device_code"]
    userCode: str
    verificationUri: str
    # 在用户确认时提供尽力而为的浏览器打开。默认 true。
    openBrowserOnConfirm: NotRequired[bool]
    # 在用户确认时提供复制 userCode。默认 true。
    copyCodeOnConfirm: NotRequired[bool]
    intervalSeconds: NotRequired[float]
    expiresInSeconds: NotRequired[float]


class AuthProgressEvent(TypedDict, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    type: Literal["progress"]
    message: str


type AuthEvent = AuthInfoEvent | AuthUrlEvent | AuthDeviceCodeEvent | AuthProgressEvent


class AuthInteraction:
    """删除凭据（登出）；与 ``modify`` 串行化."""

    signal: AbortSignal | None

    async def prompt(self, prompt: AuthPrompt) -> str:
        raise NotImplementedError

    def notify(self, event: AuthEvent) -> None:
        raise NotImplementedError


@dataclass
class ProviderAuthInteraction:
    """鉴权解析的环境访问。可注入用于测试和浏览器."""

    signal: AbortSignal
    prompt: Callable[[AuthPrompt], Awaitable[str]]
    notify: Callable[[AuthEvent], None]


class ApiKeyAuthInput(TypedDict, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    ctx: Required[AuthContext]
    credential: ApiKeyCredential
    signal: Required[AbortSignal]


class AuthCheckInput(TypedDict, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    ctx: Required[AuthContext]
    credential: ApiKeyCredential
    signal: Required[AbortSignal]


@dataclass
class ApiKeyAuth:
    """文件是否存在；支持开头的 ``~``。在浏览器中始终为 False."""

    # 显示名称，例如 "Anthropic API key"。
    name: str

    # 从已存凭据和/或环境来源解析鉴权。None = 未配置。
    # 解析是 provider 作用域的；模型特定的端点准备
    # 在鉴权解析之后进行。
    resolve: Callable[[ApiKeyAuthInput], Awaitable[AuthResult | None]] | None = None

    # 交互式设置（提示输入 key/provider env）。None = 仅环境来源。
    login: Callable[[ProviderAuthInteraction], Awaitable[ApiKeyCredential]] | None = (
        None
    )

    # 可选的、无副作用的可用性检查。当 ``resolve()`` 可能执行命令或
    # 其他请求时工作时使用。None 表示 Models 通过解析鉴权
    # 来检查可用性。
    check: Callable[[AuthCheckInput], Awaitable[AuthCheck | None]] | None = None


class LoginOptions(TypedDict, total=False):
    """为模型解析鉴权的结果."""

    # 返回此应用安装的稳定 ID，例如作为 agent host ID 发送给 OpenAI。
    # 只由需要它的登录流程调用。
    getDeviceId: Callable[[], str]
    # 此应用在登录时自我介绍的名字。默认使用 seed 的名称。
    agentName: str


@dataclass
class OAuthAuth:
    """同时服务 api-key 和 OAuth 流程的登录交互回调.

    ``prompt()`` 返回输入/选中的字符串（``select`` 返回选项 id），取消/中止时拒绝。``signal`` 中止整个登录流程；单个提示的取消使用 ``AuthPrompt["signal"]``。
    """

    # 显示名称，例如 "Anthropic (Claude Pro/Max)"。
    name: str

    login: Callable[
        [ProviderAuthInteraction, LoginOptions | None], Awaitable[OAuthCredential]
    ]

    # 交换 refresh token。网络调用；失败时抛出（invalid_grant
    # 等）。``Models`` 在存储锁下运行它。
    refresh: Callable[[OAuthCredential, AbortSignal], Awaitable[OAuthCredential]]

    # 从有效凭据无副作用地推导请求鉴权。覆盖
    # 按凭据的 baseUrl（GitHub Copilot）。异步是为了让惰性包装器
    # 在首次使用时加载实现。
    to_auth: Callable[[OAuthCredential], Awaitable[ModelAuth]]

    # 通过此鉴权方式的访问是否由 provider 订阅支持。
    is_subscription: bool | None = None
    # OAuth 登录选项的选择器标签。
    login_label: str | None = None


@dataclass
class ProviderAuth:
    """传给 provider 登录实现的归一化交互."""

    api_key: ApiKeyAuth | None = None
    oauth: OAuthAuth | None = None
