# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import argparse
import random
import sys
import os
import mimetypes
import re
import traceback
import time
mimetypes.add_type('application/javascript', '.js')
mimetypes.add_type('application/javascript', '.mjs')

import flask
from flask import request, session, jsonify, Blueprint, current_app, Response, stream_with_context
import logging

import json
import html

from data_formulator.agents.agent_concept_derive import ConceptDeriveAgent
from data_formulator.agents.agent_py_concept_derive import PyConceptDeriveAgent

from data_formulator.agents.agent_py_data_transform import PythonDataTransformationAgent
from data_formulator.agents.agent_sql_data_transform import SQLDataTransformationAgent
from data_formulator.agents.agent_py_data_rec import PythonDataRecAgent
from data_formulator.agents.agent_sql_data_rec import SQLDataRecAgent

from data_formulator.agents.agent_sort_data import SortDataAgent
from data_formulator.agents.agent_data_load import DataLoadAgent
from data_formulator.agents.agent_data_clean import DataCleanAgent
from data_formulator.agents.agent_data_clean_stream import DataCleanAgentStream
from data_formulator.agents.agent_code_explanation import CodeExplanationAgent
from data_formulator.agents.agent_query_completion import QueryCompletionAgent
from data_formulator.agents.agent_interactive_explore import InteractiveExploreAgent
from data_formulator.agents.agent_report_gen import ReportGenAgent
from data_formulator.agents.client_utils import Client

from data_formulator.db_manager import db_manager
from data_formulator.workflows.exploration_flow import run_exploration_flow_streaming

# Get logger for this module (logging config done in app.py)
logger = logging.getLogger(__name__)

agent_bp = Blueprint('agent', __name__, url_prefix='/api/agent')

def get_client(model_config):
    """构造（或复用）LLM Client。

    基于 (endpoint, model, api_key, api_base, api_version) 做进程级缓存，
    避免频繁 new Client 与底层 HTTP 连接池重复初始化。
    """

    # 只对字符串做 strip，避免破坏非字符串字段
    for key in model_config:
        if isinstance(model_config[key], str):
            model_config[key] = model_config[key].strip()

    clean_config = {
        "endpoint": model_config.get("endpoint", ""),
        "model": model_config.get("model", ""),
        "api_key": model_config.get("api_key", ""),
        "api_base": model_config.get("api_base", ""),
        "api_version": model_config.get("api_version", ""),
    }

    # Debug log: do not log API key
    try:
        logger.info(
            "LLM client config: endpoint=%s model=%s api_base=%s api_version=%s",
            clean_config.get("endpoint"),
            clean_config.get("model"),
            clean_config.get("api_base"),
            clean_config.get("api_version"),
        )
    except Exception:
        pass

    return Client.from_config(clean_config)


@agent_bp.route('/check-available-models', methods=['GET', 'POST'])
def check_available_models():
    results = []
    
    # Define configurations for different providers
    providers = ['openai', 'azure', 'anthropic', 'gemini', 'ollama']

    for provider in providers:
        # Skip if provider is not enabled
        if not os.getenv(f"{provider.upper()}_ENABLED", "").lower() == "true":
            continue
        
        api_key = os.getenv(f"{provider.upper()}_API_KEY", "")
        api_base = os.getenv(f"{provider.upper()}_API_BASE", "")
        api_version = os.getenv(f"{provider.upper()}_API_VERSION", "")
        models = os.getenv(f"{provider.upper()}_MODELS", "")

        if not (api_key or api_base):
            continue

        if not models:
            continue

        # Build config for each model
        for model in models.split(","):
            model = model.strip()
            if not model:
                continue

            model_config = {
                "id": f"{provider}-{model}-{api_key}-{api_base}-{api_version}",
                "endpoint": provider,
                "model": model,
                "api_key": api_key,
                "api_base": api_base,
                "api_version": api_version
            }

            results.append(model_config)
                
    return json.dumps(results)

def sanitize_model_error(error_message: str) -> str:
    """Sanitize model API error messages before sending to client."""
    # HTML escape the message
    message = html.escape(error_message)
    
    # Remove any potential API keys that might be in the error
    message = re.sub(r'(api[-_]?key|api[-_]?token)[=:]\s*[^\s&]+', r'\1=<redacted>', message, flags=re.IGNORECASE)
    
    # Keep only the essential error info
    if len(message) > 500:  # Truncate very long messages
        message = message[:500] + "..."
        
    return message

@agent_bp.route('/test-model', methods=['GET', 'POST'])
def test_model():
    if request.is_json:
        logger.info("# code query: ")
        content = request.get_json()

        # contains endpoint, key, model, api_base, api_version
        logger.info("content------------------------------")
        logger.info(content)

        client = get_client(content['model'])
        
        try:
            response = client.get_completion(
                messages=[
                    {"role": "system", "content": "You are a helpful assistant."},
                    {"role": "user", "content": "Respond 'I can hear you.' if you can hear me. Do not say anything other than 'I can hear you.'"},
                ]
            )

            logger.info(f"model: {content['model']}")
            content_text = ""
            try:
                content_text = (response.choices[0].message.content or "").strip()
            except Exception:
                content_text = ""
            logger.info(f"welcome message: {content_text}")

            # Connectivity test: for local/openai-compatible servers (e.g. llama.cpp),
            # do not require exact string match. Any successful completion is OK.
            if response is not None and getattr(response, "choices", None):
                result = {
                    "model": content['model'],
                    "status": 'ok',
                    "message": ""
                }
            else:
                result = {
                    "model": content['model'],
                    "status": 'error',
                    "message": "Model did not respond correctly"
                }
        except Exception as e:
            try:
                cfg = content.get('model', {}) if isinstance(content, dict) else {}
                logger.exception(
                    "test-model failed: endpoint=%s model=%s api_base=%s api_version=%s err=%s",
                    cfg.get('endpoint'),
                    cfg.get('model'),
                    cfg.get('api_base'),
                    cfg.get('api_version'),
                    sanitize_model_error(f"{type(e).__name__}: {e}"),
                )
            except Exception:
                pass

            result = {
                "model": content['model'],
                "status": 'error',
                "message": sanitize_model_error(str(e))
            }

        return json.dumps(result)
    else:
        result = {'status': 'error'}
    
    return json.dumps(result)

@agent_bp.route('/process-data-on-load', methods=['GET', 'POST'])
def process_data_on_load_request():

    if request.is_json:
        logger.info("# process data query: ")
        content = request.get_json()
        token = content["token"]

        client = get_client(content['model'])

        logger.info(f" model: {content['model']}")

        try:
            conn = db_manager.get_connection(session['session_id'])
        except Exception as e:
            conn = None

        agent = DataLoadAgent(client=client, conn=conn)
        
        candidates = agent.run(content["input_data"])
        
        candidates = [c['content'] for c in candidates if c['status'] == 'ok']

        response = flask.jsonify({ "status": "ok", "token": token, "result": candidates })
    else:
        response = flask.jsonify({ "token": -1, "status": "error", "result": [] })

    response.headers.add('Access-Control-Allow-Origin', '*')
    return response


@agent_bp.route('/derive-concept-request', methods=['GET', 'POST'])
def derive_concept_request():

    if request.is_json:
        logger.info("# code query: ")
        content = request.get_json()
        token = content["token"]

        client = get_client(content['model'])

        logger.info(f" model: {content['model']}")
        agent = ConceptDeriveAgent(client=client)

        candidates = agent.run(content["input_data"], [f['name'] for f in content["input_fields"]], 
                                       content["output_name"], content["description"])
        
        candidates = [c['code'] for c in candidates if c['status'] == 'ok']

        response = flask.jsonify({ "status": "ok", "token": token, "result": candidates })
    else:
        response = flask.jsonify({ "token": -1, "status": "error", "result": [] })

    response.headers.add('Access-Control-Allow-Origin', '*')
    return response


@agent_bp.route('/derive-py-concept', methods=['GET', 'POST'])
def derive_py_concept():

    if request.is_json:
        logger.info("# code query: ")
        content = request.get_json()
        token = content["token"]

        client = get_client(content['model'])

        logger.info(f" model: {content['model']}")
        agent = PyConceptDeriveAgent(client=client)

        results = agent.run(content["input_data"], [f['name'] for f in content["input_fields"]], 
                                       content["output_name"], content["description"])
        
        response = flask.jsonify({ "status": "ok", "token": token, "results": results })
    else:
        response = flask.jsonify({ "token": -1, "status": "error", "results": [] })

    response.headers.add('Access-Control-Allow-Origin', '*')
    return response

@agent_bp.route('/clean-data', methods=['GET', 'POST'])
def clean_data_request():

    if request.is_json:
        logger.info("# data clean request")
        content = request.get_json()
        token = content["token"]

        client = get_client(content['model'])

        logger.info(f" model: {content['model']}")
        
        agent = DataCleanAgent(client=client)

        try:
            candidates = agent.run(content.get('prompt', ''), content.get('artifacts', []), content.get('dialog', []))
        except Exception as e:
            logger.error(e)
            if 'unable to download html from url' in str(e):
                return flask.jsonify({ "token": token, "status": "error", "result":  'this website doesn\'t allow us to download html from url :(' })
            else:
                return flask.jsonify({ "token": token, "status": "error", "result": 'unable to process data clean request' })

        
        candidates = [c for c in candidates if c['status'] == 'ok']

        response = flask.jsonify({ "status": "ok", "token": token, "result": candidates })
    else:
        response = flask.jsonify({ "token": -1, "status": "error", "result": [] })

    response.headers.add('Access-Control-Allow-Origin', '*')
    return response


@agent_bp.route('/clean-data-stream', methods=['GET', 'POST'])
def clean_data_stream_request():
    def generate():
        if request.is_json:
            logger.info("# data clean stream request")
            content = request.get_json()
            token = content["token"]

            # 根据是否包含图片自动选择模型：
            # - 有 image_url: 使用 OCR_OPENAI_* 环境变量指向的多模态 OCR 模型（端口 8082）
            # - 否则: 使用前端传入的通用文本模型配置（通常是 8080 上的 gpt-oss-20b）

            artifacts = content.get('artifacts', []) or []
            has_image = any(a.get('type') == 'image_url' for a in artifacts)

            if has_image and os.getenv("OCR_OPENAI_API_BASE"):
                ocr_model_config = {
                    "endpoint": "openai",
                    "model": os.getenv("OCR_OPENAI_MODEL", "chandra-ocr"),
                    "api_key": os.getenv("OCR_OPENAI_API_KEY", ""),
                    "api_base": os.getenv("OCR_OPENAI_API_BASE", ""),
                    "api_version": "",
                }
                client = Client.from_config(ocr_model_config)
                logger.info(f" using OCR model: {ocr_model_config}")
            else:
                client = get_client(content['model'])
                logger.info(f" model: {content['model']}")
            agent = DataCleanAgentStream(client=client)

            try:
                for chunk in agent.stream(content.get('prompt', ''), content.get('artifacts', []), content.get('dialog', [])):
                    yield chunk
            except Exception as e:
                logger.error(e)
                if 'unable to download html from url' in str(e):
                    error_data = { 
                        "token": token, 
                        "status": "error", 
                        "content": {
                            "message": "this website doesn't allow us to download html from url :(",
                            "error_type": "html_download",
                            "retryable": False,
                        },
                    }
                else:
                    error_data = { 
                        "token": token, 
                        "status": "error", 
                        "content": {
                            "message": "unable to process data clean request",
                            "error_type": "internal",
                            "retryable": True,
                        },
                    }
                yield '\n' + json.dumps(error_data) + '\n'
        else:
            error_data = { 
                "token": -1, 
                "status": "error", 
                "content": {
                    "message": "Invalid request format",
                    "error_type": "bad_request",
                    "retryable": False,
                },
            }
            yield '\n' + json.dumps(error_data) + '\n'

    response = Response(
        stream_with_context(generate()),
        mimetype='application/json',
        headers={
            'Access-Control-Allow-Origin': '*',
            'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
            'Access-Control-Allow-Headers': 'Content-Type'
        }
    )
    return response


@agent_bp.route('/sort-data', methods=['GET', 'POST'])
def sort_data_request():

    if request.is_json:
        logger.info("# sort query: ")
        content = request.get_json()
        token = content["token"]

        client = get_client(content['model'])

        agent = SortDataAgent(client=client)
        candidates = agent.run(content['field'], content['items'])

        candidates = candidates if candidates != None else []
        response = flask.jsonify({ "status": "ok", "token": token, "result": candidates })
    else:
        response = flask.jsonify({ "token": -1, "status": "error", "result": [] })

    response.headers.add('Access-Control-Allow-Origin', '*')
    return response

@agent_bp.route('/derive-data', methods=['GET', 'POST'])
def derive_data():

    if request.is_json:
        logger.info("# request data: ")
        content = request.get_json()        
        token = content["token"]

        client = get_client(content['model'])

        # each table is a dict with {"name": xxx, "rows": [...]}
        input_tables = content["input_tables"]
        chart_type = content.get("chart_type", "")
        chart_encodings = content.get("chart_encodings", {})

        instruction = content["extra_prompt"]
        language = content.get("language", "python") # whether to use sql or python, default to python
        
        max_repair_attempts = content["max_repair_attempts"] if "max_repair_attempts" in content else 1
        agent_coding_rules = content.get("agent_coding_rules", "")

        if "additional_messages" in content:
            prev_messages = content["additional_messages"]
        else:
            prev_messages = []

        logger.info("== input tables ===>")
        for table in input_tables:
            logger.info(f"===> Table: {table['name']} (first 5 rows)")
            logger.info(table['rows'][:5])

        logger.info("== user spec ===")
        logger.info(chart_type)
        logger.info(chart_encodings)
        logger.info(instruction)

        mode = "transform"
        if chart_encodings == {}:
            mode = "recommendation"

        conn = db_manager.get_connection(session['session_id']) if language == "sql" else None

        if mode == "recommendation":
            # now it's in recommendation mode
            agent = SQLDataRecAgent(client=client, conn=conn, agent_coding_rules=agent_coding_rules) if language == "sql" else PythonDataRecAgent(client=client, exec_python_in_subprocess=current_app.config['CLI_ARGS']['exec_python_in_subprocess'], agent_coding_rules=agent_coding_rules)
            results = agent.run(input_tables, instruction, n=1, prev_messages=prev_messages)
        else:
            agent = SQLDataTransformationAgent(client=client, conn=conn, agent_coding_rules=agent_coding_rules) if language == "sql" else PythonDataTransformationAgent(client=client, exec_python_in_subprocess=current_app.config['CLI_ARGS']['exec_python_in_subprocess'], agent_coding_rules=agent_coding_rules)
            results = agent.run(input_tables, instruction, chart_type, chart_encodings, prev_messages)

        repair_attempts = 0
        while results[0]['status'] == 'error' and repair_attempts < max_repair_attempts: # try up to n times
            error_message = results[0]['content']

            pandas_groupby_agg_hint = ""
            if isinstance(error_message, str) and "func is expected but received tuple in **kwargs" in error_message:
                pandas_groupby_agg_hint = (
                    "\n\nHint: This looks like a pandas groupby.agg named-aggregation incompatibility. "
                    "Avoid using tuple-based named aggregation via kwargs (e.g., `.groupby(...)[col].agg(new=(col,'mean'))`). "
                    "Use a more compatible pattern such as `groupby(keys)[col].agg(['mean','std']).reset_index()` and then rename columns, "
                    "or `groupby(keys).agg({col: ['mean','std']})` and flatten column names."
                )

            new_instruction = f"We run into the following problem executing the code, please fix it:\n\n{error_message}{pandas_groupby_agg_hint}\n\nPlease think step by step, reflect why the error happens and fix the code so that no more errors would occur."

            prev_dialog = results[0]['dialog']

            # Provide a small input sample for the repair round so the model can infer
            # column types/format (e.g., string 'YYYYMM' vs int YYYYMM).
            latest_data_sample = []
            try:
                if isinstance(input_tables, list) and len(input_tables) > 0:
                    rows = input_tables[0].get('rows')
                    if isinstance(rows, list):
                        latest_data_sample = rows[:10]
            except Exception:
                latest_data_sample = []

            if mode == "transform":
                results = agent.followup(input_tables, prev_dialog, latest_data_sample, chart_type, chart_encodings, new_instruction, n=1)
            if mode == "recommendation":
                results = agent.followup(input_tables, prev_dialog, latest_data_sample, new_instruction, n=1)

            repair_attempts += 1
        
        if conn:
            conn.close()
        
        response = flask.jsonify({ "token": token, "status": "ok", "results": results })
    else:
        response = flask.jsonify({ "token": "", "status": "error", "results": [] })

    response.headers.add('Access-Control-Allow-Origin', '*')
    return response

@agent_bp.route('/explore-data-streaming', methods=['GET', 'POST'])
def explore_data_streaming():
    def generate():
        if request.is_json:
            logger.setLevel(logging.INFO)

            logger.info("# explore data request: ")
            content = request.get_json()        
            token = content["token"]

            # each table is a dict with {"name": xxx, "rows": [...]}
            input_tables = content["input_tables"]
            initial_plan = content["initial_plan"]  # The exploration question
            language = content.get("language", "python")  # whether to use sql or python, default to python
            max_iterations = content.get("max_iterations", 3)  # Number of exploration iterations
            max_repair_attempts = content.get("max_repair_attempts", 1)
            agent_exploration_rules = content.get("agent_exploration_rules", "")
            agent_coding_rules = content.get("agent_coding_rules", "")

            start_time = time.perf_counter()
            total_rows = 0
            try:
                for table in input_tables:
                    rows = table.get("rows")
                    if isinstance(rows, list):
                        total_rows += len(rows)
            except Exception:
                # If counting rows fails for any reason, fall back to 0
                total_rows = 0

            logger.info("== input tables ===>")
            for table in input_tables:
                logger.info(f"===> Table: {table['name']} (first 5 rows)")
                logger.info(table['rows'][:5])

            logger.info("== exploration question ===")
            logger.info(initial_plan)

            # Model config for the exploration flow
            model_config = {
                "endpoint": content['model']['endpoint'],
                "model": content['model']['model'],
                "api_key": content['model']['api_key'],
                "api_base": content['model'].get('api_base', ''),
                "api_version": content['model'].get('api_version', '')
            }

            session_id = session.get('session_id') if language == "sql" else None
            exec_python_in_subprocess = current_app.config['CLI_ARGS']['exec_python_in_subprocess']

            try:
                pending_lines: list[str] = []
                pending_size = 0
                FLUSH_BYTES = 4096
                FLUSH_LINES = 5

                for result in run_exploration_flow_streaming(
                    model_config=model_config,
                    input_tables=input_tables,
                    initial_plan=initial_plan,
                    language=language,
                    session_id=session_id,
                    exec_python_in_subprocess=exec_python_in_subprocess,
                    max_iterations=max_iterations,
                    max_repair_attempts=max_repair_attempts,
                    agent_exploration_rules=agent_exploration_rules,
                    agent_coding_rules=agent_coding_rules
                ):
                    response_data = { 
                        "token": token, 
                        "status": "ok", 
                        "result": result 
                    }
                    
                    line = json.dumps(response_data) + '\n'
                    pending_lines.append(line)
                    pending_size += len(line)

                    should_flush = (
                        len(pending_lines) >= FLUSH_LINES or
                        pending_size >= FLUSH_BYTES or
                        result.get("type") == "completion"
                    )

                    if should_flush:
                        yield ''.join(pending_lines)
                        pending_lines = []
                        pending_size = 0

                    # Break if we get a completion result
                    if result.get("type") == "completion":
                        break
            
                if pending_lines:
                    yield ''.join(pending_lines)
                
                elapsed_ms = (time.perf_counter() - start_time) * 1000.0
                logger.info(
                    "explore_data_streaming completed in %.1f ms (tables=%d, total_rows=%d, language=%s, max_iterations=%d)",
                    elapsed_ms,
                    len(input_tables),
                    total_rows,
                    language,
                    max_iterations,
                )

            except Exception as e:
                logger.setLevel(logging.WARNING)
                logger.error(f"Error in exploration flow: {e}")
                logger.error(traceback.format_exc())
                error_data = { 
                    "token": token, 
                    "status": "error", 
                    "result": None,
                    "error_message": str(e)
                }
                yield json.dumps(error_data) + '\n'
            
            logger.setLevel(logging.WARNING)

        else:
            error_data = { 
                "token": "", 
                "status": "error", 
                "result": None,
                "error_message": "Invalid request format"
            }
            yield json.dumps(error_data) + '\n'

    response = Response(
        stream_with_context(generate()),
        mimetype='application/json',
        headers={
            'Access-Control-Allow-Origin': '*',
            'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
            'Access-Control-Allow-Headers': 'Content-Type'
        }
    )
    return response


@agent_bp.route('/refine-data', methods=['GET', 'POST'])
def refine_data():

    if request.is_json:
        logger.info("# request data: ")
        content = request.get_json()        
        token = content["token"]


        client = get_client(content['model'])

        # each table is a dict with {"name": xxx, "rows": [...]}
        input_tables = content["input_tables"]
        dialog = content["dialog"]

        chart_type = content.get("chart_type", "")
        chart_encodings = content.get("chart_encodings", {})

        new_instruction = content["new_instruction"]
        latest_data_sample = content["latest_data_sample"]
        max_repair_attempts = content.get("max_repair_attempts", 1)
        agent_coding_rules = content.get("agent_coding_rules", "")
        
        language = content.get("language", "python") # whether to use sql or python, default to python

        logger.info("== input tables ===>")
        for table in input_tables:
            logger.info(f"===> Table: {table['name']} (first 5 rows)")
            logger.info(table['rows'][:5])
        
        logger.info("== user spec ===>")
        logger.info(chart_type)
        logger.info(chart_encodings)
        logger.info(new_instruction)

        conn = db_manager.get_connection(session['session_id']) if language == "sql" else None

        # always resort to the data transform agent       
        agent = SQLDataTransformationAgent(client=client, conn=conn, agent_coding_rules=agent_coding_rules) if language == "sql" else PythonDataTransformationAgent(client=client, exec_python_in_subprocess=current_app.config['CLI_ARGS']['exec_python_in_subprocess'], agent_coding_rules=agent_coding_rules)
        results = agent.followup(input_tables, dialog, latest_data_sample, chart_type, chart_encodings, new_instruction, n=1)

        repair_attempts = 0
        while results[0]['status'] == 'error' and repair_attempts < max_repair_attempts: # only try once
            error_message = results[0]['content']

            pandas_groupby_agg_hint = ""
            if isinstance(error_message, str) and "func is expected but received tuple in **kwargs" in error_message:
                pandas_groupby_agg_hint = (
                    "\n\nHint: This looks like a pandas groupby.agg named-aggregation incompatibility. "
                    "Avoid using tuple-based named aggregation via kwargs (e.g., `.groupby(...)[col].agg(new=(col,'mean'))`). "
                    "Use a more compatible pattern such as `groupby(keys)[col].agg(['mean','std']).reset_index()` and then rename columns, "
                    "or `groupby(keys).agg({col: ['mean','std']})` and flatten column names."
                )

            new_instruction = f"We run into the following problem executing the code, please fix it:\n\n{error_message}{pandas_groupby_agg_hint}\n\nPlease think step by step, reflect why the error happens and fix the code so that no more errors would occur."
            prev_dialog = results[0]['dialog']

            results = agent.followup(input_tables, prev_dialog, [], chart_type, chart_encodings, new_instruction, n=1)
            repair_attempts += 1

        if conn:
            conn.close()

        response = flask.jsonify({ "token": token, "status": "ok", "results": results})
    else:
        response = flask.jsonify({ "token": "", "status": "error", "results": []})

    response.headers.add('Access-Control-Allow-Origin', '*')
    return response

@agent_bp.route('/code-expl', methods=['GET', 'POST'])
def request_code_expl():
    if request.is_json:
        logger.info("# request data: ")
        content = request.get_json()        
        client = get_client(content['model'])

        # each table is a dict with {"name": xxx, "rows": [...]}
        input_tables = content["input_tables"]
        code = content["code"]
        
        code_expl_agent = CodeExplanationAgent(client=client)
        candidates = code_expl_agent.run(input_tables, code)
        
        # Return the first candidate's content as JSON
        if candidates and len(candidates) > 0:
            result = candidates[0]
            if result['status'] == 'ok':
                return jsonify(result)
            else:
                return jsonify(result), 400
        else:
            return jsonify({'error': 'No explanation generated'}), 400
    else:
        return jsonify({'error': 'Invalid request format'}), 400

@agent_bp.route('/query-completion', methods=['POST'])
def query_completion():
    if request.is_json:
        logger.info("# request data: ")
        content = request.get_json()        

        client = get_client(content['model'])

        data_source_metadata = content["data_source_metadata"]
        query = content["query"]

        query_completion_agent = QueryCompletionAgent(client=client)
        reasoning, query = query_completion_agent.run(data_source_metadata, query)
        response = flask.jsonify({ "token": "", "status": "ok", "reasoning": reasoning, "query": query })
    else:
        response = flask.jsonify({ "token": "", "status": "error", "reasoning": "unable to complete query", "query": "" })

    response.headers.add('Access-Control-Allow-Origin', '*')
    return response

@agent_bp.route('/get-recommendation-questions', methods=['GET', 'POST'])
def get_recommendation_questions():
    def generate():
        if request.is_json:
            logger.info("# get recommendation questions request")
            content = request.get_json()
            token = content.get("token", "")

            client = get_client(content['model'])

            language = content.get("language", "python")
            if language == "sql":
                db_conn = db_manager.get_connection(session['session_id'])
            else:
                db_conn = None

            agent_exploration_rules = content.get("agent_exploration_rules", "")
            ui_language = content.get("ui_language") or content.get("locale") or request.headers.get("Accept-Language", "")
            if isinstance(ui_language, str) and "zh" in ui_language.lower():
                agent_exploration_rules = (agent_exploration_rules + "\n\n" if agent_exploration_rules else "") + (
                    "All outputs (text/goal/difficulty/tag) must be in Chinese."
                )
            agent = InteractiveExploreAgent(client=client, agent_exploration_rules=agent_exploration_rules, db_conn=db_conn)

            # Get input tables from the request
            input_tables = content.get("input_tables", [])
            
            # Get exploration thread if provided (for context from previous explorations)
            mode = content.get("mode", "interactive")
            start_question = content.get("start_question", None)
            exploration_thread = content.get("exploration_thread", None)
            current_chart = content.get("current_chart", None)
            current_data_sample = content.get("current_data_sample", None)

            try:
                # agent.run 会以 stream=True 的方式逐 token/逐字符 yield。
                # 这里必须按“行”缓冲：只有收齐完整的 `data: {json}` 一行后，
                # 才作为一个 SSE event 输出，否则浏览器会看到 `data: data`、`data: :` 等碎片。
                buf = ""
                for chunk in agent.run(input_tables, start_question, exploration_thread, current_data_sample, current_chart, mode):
                    if isinstance(chunk, bytes):
                        chunk = chunk.decode('utf-8', errors='replace')
                    buf += str(chunk)

                    while "\n" in buf:
                        line, buf = buf.split("\n", 1)
                        line = line.rstrip("\r")
                        if not line.strip():
                            continue

                        # 期望模型输出格式：data: { ...json... }
                        if line.startswith("data:"):
                            payload = line[len("data:"):].strip()
                            if payload:
                                yield "data: " + payload + "\n\n"
                        else:
                            # 兼容模型偶尔直接输出 JSON 行（无 data: 前缀）
                            payload = line.strip()
                            if payload.startswith("{") or payload.startswith("["):
                                yield "data: " + payload + "\n\n"

                # Flush remaining buffer if the model didn't end with a newline
                tail = buf.strip()
                if tail:
                    if tail.startswith("data:"):
                        payload = tail[len("data:"):].strip()
                        if payload:
                            yield "data: " + payload + "\n\n"
                    elif tail.startswith("{") or tail.startswith("["):
                        yield "data: " + tail + "\n\n"
            except Exception as e:
                logger.error(e)
                error_data = {
                    "type": "error",
                    "content": "unable to process recommendation questions request"
                }
                yield 'data: ' + json.dumps(error_data) + '\n\n'
        else:
            error_data = { 
                "content": "Invalid request format" 
            }
            yield 'data: ' + json.dumps({"type": "error", **error_data}) + '\n\n'

    response = Response(
        stream_with_context(generate()),
        mimetype='text/event-stream',
        headers={
            'Access-Control-Allow-Origin': '*',
            'Cache-Control': 'no-cache',
            'X-Accel-Buffering': 'no',
        }
    )
    return response

@agent_bp.route('/generate-report-stream', methods=['GET', 'POST'])
def generate_report_stream():
    def generate():
        if request.is_json:
            logger.info("# generate report stream request")
            content = request.get_json()
            token = content.get("token", "")

            client = get_client(content['model'])

            language = content.get("language", "python")
            if language == "sql":
                db_conn = db_manager.get_connection(session['session_id'])
            else:
                db_conn = None

            agent = ReportGenAgent(client=client, conn=db_conn)

            # Get input tables and charts from the request
            input_tables = content.get("input_tables", [])
            charts = content.get("charts", [])
            style = content.get("style", "blog post")

            try:
                for chunk in agent.stream(input_tables, charts, style):
                    yield chunk
            except Exception as e:
                logger.error(e)
                error_data = { 
                    "content": "unable to process report generation request" 
                }
                yield 'error: ' + json.dumps(error_data) + '\n'
        else:
            error_data = { 
                "content": "Invalid request format" 
            }
            yield 'error: ' + json.dumps(error_data) + '\n'

    response = Response(
        stream_with_context(generate()),
        mimetype='application/json',
        headers={ 'Access-Control-Allow-Origin': '*',  }
    )
    return response
