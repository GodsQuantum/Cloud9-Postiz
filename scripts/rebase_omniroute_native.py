#!/usr/bin/env python3
"""Adapt the native OpenaiService architecture without reverting upstream features."""
from pathlib import Path
import re
import sys
import subprocess
import tempfile

root=Path(sys.argv[1])
patch=Path(sys.argv[2])
lib=root/"libraries/nestjs-libraries/src"

def once(text,old,new):
    if text.count(old)!=1:
        raise ValueError("Unexpected native source context: "+old[:100])
    return text.replace(old,new,1)

def update(path,fn):
    text=path.read_text()
    result=fn(text)
    if result==text:
        raise ValueError("No native rebase delta: "+str(path))
    path.write_text(result)

# Current upstream routes both image workflows through native OpenaiService.
for file in ("agent/agent.graph.service.ts","database/prisma/autopost/autopost.service.ts"):
    s=(lib/file).read_text()
    assert "this._openaiService.generateImage(" in s and "DallEAPIWrapper" not in s

with tempfile.TemporaryDirectory() as name:
    temp=Path(name)
    count=subprocess.check_output(["git","mailsplit","-o"+name,str(patch)],text=True).strip()
    assert count=="3"
    with (temp/"0002").open("rb") as f:
        subprocess.run(["git","mailinfo",str(temp/"message"),str(temp/"diff")],stdin=f,check=True,stdout=subprocess.DEVNULL)
    image_path="libraries/nestjs-libraries/src/openai/image.generator.ts"
    subprocess.run(["git","apply","--check","--include="+image_path,str(temp/"diff")],cwd=root,check=True)
    subprocess.run(["git","apply","--include="+image_path,str(temp/"diff")],cwd=root,check=True)

def image(s):
    s=once(s,"import OpenAI from 'openai';","import OpenAI from 'openai';\nimport { getSsrfSafeDispatcher } from '@gitroom/nestjs-libraries/dtos/webhooks/ssrf.safe.dispatcher';")
    # Native gpt-image does not accept response_format; custom compatible aliases
    # continue to request b64_json as before.
    s=once(s,"      response_format: 'b64_json',","      ...(/^(gpt-image|chatgpt-image)/.test(imageModel) ? {} : { response_format: 'b64_json' }),")
    s=once(s,"    const response = await fetch(image.url);","    const response = await fetch(image.url, {\n      // @ts-ignore -- native undici dispatcher\n      dispatcher: getSsrfSafeDispatcher(),\n      signal: AbortSignal.timeout(60000),\n    });")
    return s
update(lib/"openai/image.generator.ts",image)

def graph(s):
    m=re.findall(r"const model = new ChatOpenAI\(\{[\s\S]*?\n\}\);",s)
    assert len(m)==1
    old=m[0]
    new=once(old,"apiKey: process.env.OPENAI_API_KEY || 'sk-proj-',","apiKey: process.env.POSTIZ_LLM_API_KEY || process.env.OPENAI_API_KEY || 'sk-proj-',")
    model=re.findall(r"model: '([^']+)',",new)
    assert len(model)==1
    new=once(new,"model: '"+model[0]+"',","model: process.env.POSTIZ_LLM_MODEL || '"+model[0]+"',\n  configuration: process.env.POSTIZ_LLM_BASE_URL\n    ? { baseURL: process.env.POSTIZ_LLM_BASE_URL }\n    : undefined,")
    if "useResponsesApi: true," in new:
        # Preserve native Responses for direct OpenAI, and the previous
        # Chat Completions-compatible behavior on a custom routed combo.
        new=once(new,"useResponsesApi: true,","useResponsesApi: process.env.POSTIZ_LLM_USE_RESPONSES_API === undefined\n    ? !process.env.POSTIZ_LLM_BASE_URL\n    : process.env.POSTIZ_LLM_USE_RESPONSES_API === 'true',")
    return once(s,old,new)
for f in ("agent/agent.graph.insert.service.ts","agent/agent.graph.service.ts","database/prisma/autopost/autopost.service.ts"):
    update(lib/f,graph)

def openai(s):
    old="const openai = new OpenAI({\n  apiKey: process.env.OPENAI_API_KEY || 'sk-proj-',\n});"
    models=set(re.findall(r"model: '([^']+)',",s))
    chat_models={m for m in models if not m.startswith(("gpt-image","chatgpt-image"))}
    assert len(chat_models)==1
    model=chat_models.pop()
    s=once(s,old,"const textOpenai = new OpenAI({\n  apiKey: process.env.POSTIZ_LLM_API_KEY || process.env.OPENAI_API_KEY || 'sk-proj-',\n  ...(process.env.POSTIZ_LLM_BASE_URL ? { baseURL: process.env.POSTIZ_LLM_BASE_URL } : {}),\n});\nconst textModel = process.env.POSTIZ_LLM_MODEL || '"+model+"';")
    s=once(s,"import OpenAI from 'openai';","import OpenAI from 'openai';\nimport { generateImageBase64 } from '@gitroom/nestjs-libraries/openai/image.generator';")
    # Keep every current upstream chat method, including independent requests,
    # prompt, retry, timeout and structured-output behavior.
    assert s.count("openai.chat.completions.")>=8
    s=s.replace("openai.chat.completions.","textOpenai.chat.completions.").replace("model: '"+model+"',","model: textModel,")
    match=re.findall(r"  async generateImage\(prompt: string, isVertical = false\) \{[\s\S]*?\n  \}\n\n(?=  async )",s)
    assert len(match)==1 and "openai.images.generate(" in match[0]
    s=once(s,match[0],"  async generateImage(prompt: string, isVertical = false) {\n    return generateImageBase64(prompt, isVertical);\n  }\n\n")
    assert "openai.chat.completions." not in s and "openai.images.generate(" not in s
    return s
update(lib/"openai/openai.service.ts",openai)

def copilot(s):
    model=set(re.findall(r"model: '([^']+)',",s))
    assert len(model)==1
    model=model.pop()
    s=once(s,"import { RequestContext } from '@mastra/core/di';","import { RequestContext } from '@mastra/core/di';\nimport OpenAI from 'openai';")
    s=once(s,"export type ChannelsContext = {","const postizLlmApiKey = process.env.POSTIZ_LLM_API_KEY || process.env.OPENAI_API_KEY;\nconst postizLlmModel = process.env.POSTIZ_LLM_MODEL || '"+model+"';\nconst postizLlmClient = new OpenAI({\n  apiKey: postizLlmApiKey || 'sk-proj-',\n  ...(process.env.POSTIZ_LLM_BASE_URL ? { baseURL: process.env.POSTIZ_LLM_BASE_URL } : {}),\n});\n\nexport type ChannelsContext = {")
    assert s.count("process.env.OPENAI_API_KEY ===")==4 and s.count("model: '"+model+"',")==2
    s=s.replace("process.env.OPENAI_API_KEY ===","postizLlmApiKey ===")
    return s.replace("model: '"+model+"',","openai: postizLlmClient as any,\n        model: postizLlmModel,")
update(root/"apps/backend/src/api/routes/copilot.controller.ts",copilot)

def agent(s):
    models=re.findall(r"model: openai\('([^']+)'\),",s)
    assert len(models)==1
    s=once(s,"import { openai } from '@ai-sdk/openai';","import { createOpenAI } from '@ai-sdk/openai';")
    s=once(s,"export const AgentState = object({","const postizLlm = createOpenAI({\n  apiKey: process.env.POSTIZ_LLM_API_KEY || process.env.OPENAI_API_KEY || 'sk-proj-',\n  ...(process.env.POSTIZ_LLM_BASE_URL ? { baseURL: process.env.POSTIZ_LLM_BASE_URL } : {}),\n});\nconst postizLlmModel = process.env.POSTIZ_LLM_MODEL || '"+models[0]+"';\n\nexport const AgentState = object({")
    s=once(s,"model: openai('"+models[0]+"'),","model: process.env.POSTIZ_LLM_BASE_URL ? postizLlm.chat(postizLlmModel) : postizLlm(postizLlmModel),")
    assert "POSTIZ_AGENT_STYLE_PATH" in s
    return s
update(lib/"chat/load.tools.service.ts",agent)
assert "TranscribeLocalMediaTool" in (lib/"chat/tools/tool.list.ts").read_text()
print("POSTIZ_NATIVE_OPENAI_SERVICE_ROUTING_PASS")
