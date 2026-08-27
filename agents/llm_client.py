"""不依赖工具和 MCP 初始化的基础语言模型客户端。"""

from langchain_openai import ChatOpenAI

from config import load_api_config


api_config = load_api_config(model_type="openai")
llm_extra_body = {"reasoning_split": True} if api_config["reasoning_split"] else None

# 路由、文档问答和审查节点共享同一份当前模型配置。
llm = ChatOpenAI(
    model=api_config["model_name"],
    api_key=api_config["api_key"],
    base_url=api_config["base_url"],
    max_completion_tokens=api_config["max_tokens"],
    timeout=api_config["timeout"],
    temperature=api_config["temperature"],
    streaming=False,
    max_retries=api_config["max_retries"],
    extra_body=llm_extra_body,
)
