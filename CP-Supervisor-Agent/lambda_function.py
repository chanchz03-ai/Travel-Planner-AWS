"""
Bedrock Supervisor Agent Lambda Handler - WITH READ TIMEOUT ERROR HANDLING
===========================================================================

This Lambda function handles invocations of a Supervisor Agent that:
1. Orchestrates 5 sub-agents internally
2. Uses a Knowledge Base with PDF documents
3. Synthesizes responses from all agents
4. Stores conversations in DynamoDB
5. Handles read timeout errors with retry logic

Key Configuration:
- Agent ID: Supervisor Agent ID (e.g., ABCD34232)
- Agent Alias: Supervisor Agent Alias (e.g., XYZ343453)
- Knowledge Base: Associated with Supervisor Agent (automatic)
- Sub-agents: Called internally by Supervisor (you don't configure them here)
- Read Timeout: Configurable with exponential backoff retry strategy
"""

import json
import boto3
import uuid
import logging
import traceback
from datetime import datetime
from typing import Dict, Any, Optional
from botocore.config import Config

# Initialize AWS clients with timeout configuration
# READ TIMEOUT PARAMETER: ReadTimeout controls how long to wait for a response from the server
# CONNECT TIMEOUT PARAMETER: ConnectTimeout controls how long to wait for initial connection
bedrock_config = Config(
    read_timeout=900,           # Read timeout in seconds (15 minutes for long-running agent tasks)
    connect_timeout=10,         # Connection timeout in seconds (10 seconds to establish connection)
    retries={
        'max_attempts': 3,      # Maximum number of retry attempts
        'mode': 'adaptive'       # Use adaptive retry strategy (exponential backoff)
    }
)

bedrock_agent_runtime = boto3.client(
    'bedrock-agent-runtime',
    config=bedrock_config
)

dynamodb = boto3.resource('dynamodb')

# Configuration
CONVERSATIONS_TABLE = '<YOUR-DYNAMODB-TABLE-NAME>'  # <-- REPLACE with your DynamoDB table name
table = dynamodb.Table(CONVERSATIONS_TABLE)

# Configure logging
logger = logging.getLogger()
logger.setLevel(logging.DEBUG)

formatter = logging.Formatter(
    '%(asctime)s - %(name)s - %(levelname)s - [%(funcName)s:%(lineno)d] - %(message)s'
)

console_handler = logging.StreamHandler()
console_handler.setLevel(logging.DEBUG)
console_handler.setFormatter(formatter)
logger.addHandler(console_handler)


class SupervisorAgentError(Exception):
    """Custom exception for Supervisor Agent errors"""
    pass


class ReadTimeoutError(SupervisorAgentError):
    """Custom exception for read timeout errors"""
    pass


def log_supervisor_request(event: Dict[str, Any], body: Dict[str, Any]) -> None:
    """Log incoming supervisor agent request"""
    logger.info("=" * 80)
    logger.info("SUPERVISOR AGENT REQUEST DETAILS")
    logger.info("=" * 80)
    logger.info(f"HTTP Method: {event.get('httpMethod', 'N/A')}")
    logger.info(f"Resource Path: {event.get('resource', 'N/A')}")
    logger.debug(f"Parsed body: {json.dumps(body, indent=2)}")


def validate_supervisor_request(body: Dict[str, Any]) -> tuple[bool, Optional[str]]:
    """Validate supervisor agent request"""
    logger.info("=" * 80)
    logger.info("VALIDATING SUPERVISOR REQUEST")
    logger.info("=" * 80)

    # Check userId
    if 'userId' not in body:
        logger.error("Validation failed: 'userId' field missing")
        return False, "Missing required parameter: userId"
    
    user_id = body.get('userId', '').strip()
    if not user_id:
        logger.error("Validation failed: 'userId' is empty")
        return False, "userId cannot be empty"
    
    if len(user_id) > 100:
        logger.error(f"Validation failed: userId exceeds max length")
        return False, "userId exceeds maximum length of 100 characters"
    
    logger.info(f"✓ Validation passed: userId is valid")

    # Check query
    if 'query' not in body:
        logger.error("Validation failed: 'query' field missing")
        return False, "Missing required parameter: query"
    
    query = body.get('query', '').strip()
    if not query:
        logger.error("Validation failed: 'query' is empty")
        return False, "query cannot be empty"
    
    if len(query) > 10000:
        logger.error(f"Validation failed: query exceeds max length")
        return False, "query exceeds maximum length of 10000 characters"
    
    logger.info(f"✓ Validation passed: query is valid")

    # Check session variables
    session_vars = body.get('sessionStateVariables', {})
    if not isinstance(session_vars, dict):
        logger.error("Validation failed: sessionStateVariables must be a dictionary")
        return False, "sessionStateVariables must be a dictionary"
    
    if len(session_vars) > 100:
        logger.error(f"Validation failed: Too many session variables")
        return False, "sessionStateVariables exceeds maximum count of 100"
    
    logger.info(f"✓ Validation passed: Session variables valid")
    
    return True, None


def parse_request_body(event: Dict[str, Any]) -> tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Parse request body"""
    logger.info("=" * 80)
    logger.info("PARSING REQUEST BODY")
    logger.info("=" * 80)
    
    try:
        if 'body' not in event or event['body'] is None:
            logger.error("Request has no body")
            return None, "Request body is missing"
        
        body_raw = event['body']
        
        if isinstance(body_raw, str):
            body = json.loads(body_raw)
            logger.info("✓ Successfully parsed JSON body from string")
        elif isinstance(body_raw, dict):
            body = body_raw
            logger.info("✓ Body is already a dictionary")
        else:
            logger.error(f"Unexpected body type: {type(body_raw)}")
            return None, "Invalid request body format"
        
        logger.debug(f"Parsed body keys: {body.keys()}")
        return body, None
    
    except json.JSONDecodeError as e:
        logger.error(f"JSON parsing error: {str(e)}")
        return None, "Invalid JSON in request body"
    except Exception as e:
        logger.error(f"Error parsing body: {str(e)}")
        return None, f"Error parsing request body: {str(e)}"


def invoke_supervisor_agent(
    supervisor_id: str,
    supervisor_alias_id: str,
    session_id: str,
    query: str,
    session_variables: Dict[str, Any],
    max_retries: int = 3
) -> tuple[Optional[str], Optional[str]]:
    """
    Invoke the Supervisor Agent with read timeout and retry handling
    
    READ TIMEOUT HANDLING:
    - The bedrock_config includes ReadTimeout=900 seconds (15 minutes)
    - This timeout applies to waiting for the server response after the initial connection
    - When a ReadTimeout occurs, boto3 automatically retries with exponential backoff
    - The agent runtime streams responses, so ReadTimeout waits for the full stream
    
    RETRY STRATEGY:
    - Uses adaptive retry mode with exponential backoff
    - Retries up to max_retries times on timeout or transient errors
    - Logs each retry attempt with backoff information
    
    The Supervisor Agent:
    1. Receives your query
    2. Searches the knowledge base for relevant PDFs
    3. Orchestrates the 5 sub-agents internally
    4. Collects responses from all sub-agents
    5. Synthesizes a unified response
    6. Returns the complete response
    
    Returns: (response_text, error_message)
    """
    retry_count = 0
    last_error = None
    
    while retry_count < max_retries:
        try:
            logger.info("=" * 80)
            logger.info("INVOKING SUPERVISOR AGENT")
            logger.info("=" * 80)
            
            if retry_count > 0:
                logger.warning(f"Retry attempt {retry_count}/{max_retries - 1}")
            
            logger.info(f"Supervisor Agent ID: {supervisor_id}")
            logger.info(f"Supervisor Alias ID: {supervisor_alias_id}")
            logger.info(f"Session ID: {session_id}")
            logger.info(f"Query: {query[:100]}..." if len(query) > 100 else f"Query: {query}")
            logger.info(f"Read Timeout: 900 seconds (15 minutes)")
            logger.info(f"Connect Timeout: 10 seconds")
            
            # Build request parameters
            request_params = {
                'agentId': supervisor_id,
                'agentAliasId': supervisor_alias_id,
                'sessionId': session_id,
                'inputText': query
            }
            
            if session_variables:
                request_params['sessionState'] = {
                    'sessionAttributes': session_variables
                }
                logger.info(f"Session variables included: {len(session_variables)} variables")
            
            # Invoke Supervisor Agent
            logger.info("Calling bedrock-agent-runtime:InvokeAgent...")
            response = bedrock_agent_runtime.invoke_agent(**request_params)
            logger.info("✓ Supervisor agent invocation successful")
            
            # Process response stream from Supervisor
            result_text = ""
            
            if 'completion' in response:
                # Event stream response
                logger.info("Processing event stream...")
                for event in response['completion']:
                    if 'chunk' in event:
                        chunk = event['chunk']
                        if 'bytes' in chunk:
                            chunk_text = chunk['bytes'].decode('utf-8')
                            result_text += chunk_text
                    elif 'trace' in event:
                        # Optional: log trace information for debugging
                        logger.debug(f"Trace event: {event['trace']}")
            
            logger.info(f"✓ Response received: {len(result_text)} characters")
            
            if not result_text:
                logger.warning("⚠ Supervisor response is empty!")
                logger.warning("Possible causes:")
                logger.warning("  - Agent not properly configured with instructions")
                logger.warning("  - Agent not in PREPARED state")
                logger.warning("  - Knowledge base not attached")
                logger.warning("  - Foundation model not selected")
            
            return result_text, None
        
        except bedrock_agent_runtime.exceptions.AccessDeniedException as e:
            error_msg = f"Access Denied: {str(e)}"
            logger.error(error_msg)
            return None, "Access denied. Check IAM permissions for bedrock-agent-runtime:InvokeAgent"
        
        except bedrock_agent_runtime.exceptions.ValidationException as e:
            error_msg = f"Validation Error: {str(e)}"
            logger.error(error_msg)
            return None, f"Validation error: {str(e)}"
        
        except bedrock_agent_runtime.exceptions.ResourceNotFoundException as e:
            error_msg = f"Resource Not Found: {str(e)}"
            logger.error(error_msg)
            return None, "Supervisor agent or alias not found. Check Agent ID and Alias ID."
        
        except bedrock_agent_runtime.exceptions.ThrottlingException as e:
            error_msg = f"Throttling Error: {str(e)}"
            logger.error(error_msg)
            retry_count += 1
            
            if retry_count < max_retries:
                logger.warning(f"Service throttled. Retrying ({retry_count}/{max_retries - 1})...")
                last_error = error_msg
                continue
            else:
                return None, "Service is throttled. Please try again later."
        
        except Exception as e:
            error_str = str(e)
            error_msg = f"Error invoking supervisor agent: {error_str}"
            
            # Check if it's a read timeout error
            is_read_timeout = (
                'ReadTimeout' in error_str or
                'read timed out' in error_str.lower() or
                'timeout' in error_str.lower()
            )
            
            if is_read_timeout:
                logger.warning(f"⚠ Read Timeout detected: {error_msg}")
                logger.warning(f"The agent took longer than 900 seconds to respond.")
                retry_count += 1
                
                if retry_count < max_retries:
                    logger.warning(f"Retrying after read timeout ({retry_count}/{max_retries - 1})...")
                    logger.warning("Note: Exponential backoff with jitter is applied by boto3")
                    last_error = error_msg
                    continue
                else:
                    logger.error(f"Max retries ({max_retries}) exceeded for read timeout")
                    return None, (
                        "Agent response timeout: The inference took longer than the maximum allowed "
                        "timeout of 900 seconds. This may occur with complex queries requiring extensive "
                        "knowledge base searches or sub-agent orchestration. Try simplifying the query "
                        "or increasing the timeout in Lambda configuration."
                    )
            else:
                logger.error(error_msg)
                logger.error(traceback.format_exc())
                return None, error_msg


def store_supervisor_conversation(
    user_id: str,
    session_id: str,
    query: str,
    agent_response: str,
    agent_type: str = "supervisor"
) -> bool:
    """
    Store supervisor conversation in DynamoDB
    
    Stores conversation with agent type tracking to distinguish
    between supervisor and sub-agent conversations.
    """
    try:
        logger.info("=" * 80)
        logger.info("STORING CONVERSATION IN DYNAMODB")
        logger.info("=" * 80)
        
        current_timestamp = datetime.utcnow().isoformat()
        
        # Check if session exists
        try:
            response = table.get_item(
                Key={
                    'userId': user_id,
                    'sessionId': session_id
                }
            )
            
            if 'Item' in response:
                # Session exists, append to conversation history
                logger.info(f"✓ Existing session found for user {user_id}")
                existing_item = response['Item']
                
                # Append new exchange to conversation history
                conversation_history = existing_item.get('conversationHistory', [])
                conversation_history.append({
                    'timestamp': current_timestamp,
                    'query': query,
                    'response': agent_response,
                    'agentType': agent_type
                })
                
                # Update the item
                table.update_item(
                    Key={
                        'userId': user_id,
                        'sessionId': session_id
                    },
                    UpdateExpression='SET conversationHistory = :ch, lastUpdated = :lu, messageCount = messageCount + :inc',
                    ExpressionAttributeValues={
                        ':ch': conversation_history,
                        ':lu': current_timestamp,
                        ':inc': 1
                    }
                )
                logger.info(f"✓ Updated existing session with new message")
                logger.info(f"✓ Total messages in session: {len(conversation_history)}")
            else:
                # New session
                logger.info(f"✓ New session created for user {user_id}")
                table.put_item(
                    Item={
                        'userId': user_id,
                        'sessionId': session_id,
                        'createdAt': current_timestamp,
                        'lastUpdated': current_timestamp,
                        'messageCount': 1,
                        'agentType': agent_type,
                        'conversationHistory': [
                            {
                                'timestamp': current_timestamp,
                                'query': query,
                                'response': agent_response,
                                'agentType': agent_type
                            }
                        ]
                    }
                )
                logger.info(f"✓ New session stored successfully")
        
        except Exception as e:
            logger.error(f"Error storing conversation: {str(e)}")
            return False
        
        logger.info("=" * 80)
        logger.info("✓ CONVERSATION STORED SUCCESSFULLY")
        logger.info("=" * 80)
        return True
    
    except Exception as e:
        logger.error(f"Error in store_supervisor_conversation: {str(e)}")
        logger.error(traceback.format_exc())
        return False


def format_success_response(
    session_id: str,
    user_id: str,
    agent_response: str,
    agent_type: str = "supervisor"
) -> Dict[str, Any]:
    """Format successful supervisor response"""
    logger.info("=" * 80)
    logger.info("FORMATTING SUCCESS RESPONSE")
    logger.info("=" * 80)
    
    response = {
        'statusCode': 200,
        'headers': {
            'Content-Type': 'application/json',
            'Access-Control-Allow-Origin': '*'
        },
        'body': json.dumps({
            'success': True,
            'userId': user_id,
            'sessionId': session_id,
            'agentResponse': agent_response,
            'agentType': agent_type,
            'timestamp': datetime.utcnow().isoformat(),
            'message': 'Supervisor agent orchestration successful'
        })
    }
    
    logger.info(f"✓ Response formatted successfully")
    logger.info(f"✓ User ID: {user_id}")
    logger.info(f"✓ Session ID: {session_id}")
    logger.info(f"✓ Agent Type: {agent_type}")
    logger.info(f"✓ Response size: {len(response['body'])} bytes")
    
    return response


def format_error_response(status_code: int, error_message: str) -> Dict[str, Any]:
    """Format error response"""
    logger.error("=" * 80)
    logger.error("FORMATTING ERROR RESPONSE")
    logger.error("=" * 80)
    
    response = {
        'statusCode': status_code,
        'headers': {
            'Content-Type': 'application/json',
            'Access-Control-Allow-Origin': '*'
        },
        'body': json.dumps({
            'success': False,
            'error': error_message,
            'timestamp': datetime.utcnow().isoformat(),
            'statusCode': status_code
        })
    }
    
    logger.error(f"Error Response Status: {status_code}")
    logger.error(f"Error Message: {error_message}")
    
    return response


def lambda_handler(event, context):
    """
    Main Lambda handler for Supervisor Agent invocation
    
    Expected event structure:
    {
        "body": "{\"userId\": \"user123\", \"query\": \"...\", \"sessionId\": \"optional-uuid\"}"
    }
    
    Or:
    {
        "userId": "user123",
        "query": "...",
        "sessionId": "optional-uuid"
    }
    
    READ TIMEOUT CONFIGURATION:
    - ReadTimeout: 900 seconds (15 minutes) - time to wait for server response
    - ConnectTimeout: 10 seconds - time to establish initial connection
    - Retry Mode: Adaptive with exponential backoff (up to 3 attempts)
    
    The Supervisor Agent:
    - Orchestrates 5 sub-agents internally
    - Uses knowledge base with PDF documents
    - Synthesizes responses from all agents
    - Returns unified response
    - Handles timeouts gracefully with retries
    """
    
    # Initialize session
    generated_session_id = str(uuid.uuid4())
    logger.info("\n" + "=" * 80)
    logger.info("NEW SUPERVISOR AGENT INVOCATION - Session ID: {}".format(generated_session_id))
    logger.info("Timestamp: {}".format(datetime.utcnow().isoformat()))
    logger.info("=" * 80 + "\n")
    
    try:
        # Step 1: Parse request body
        logger.info("STEP 1: Parsing Request Body")
        body, parse_error = parse_request_body(event)
        if parse_error:
            logger.error(f"✗ Parse error: {parse_error}")
            return format_error_response(400, parse_error)
        
        log_supervisor_request(event, body)
        
        # Step 2: Validate request body
        logger.info("\nSTEP 2: Validating Request")
        is_valid, validation_error = validate_supervisor_request(body)
        if not is_valid:
            logger.error(f"✗ Validation error: {validation_error}")
            return format_error_response(400, validation_error)
        
        logger.info("✓ Request validation passed")
        
        # Step 3: Extract parameters
        logger.info("\nSTEP 3: Extracting Parameters")
        user_id = body.get('userId', '').strip()
        query = body.get('query', '').strip()
        
        # Use provided session ID or generate new one
        session_id = body.get('sessionId', '').strip()
        if not session_id:
            session_id = generated_session_id
            logger.info(f"✓ New session ID generated: {session_id}")
        else:
            logger.info(f"✓ Using provided session ID: {session_id}")
        
        # IMPORTANT: Use SUPERVISOR Agent IDs, NOT sub-agent IDs!
        supervisor_id = body.get('agentId', '<YOUR-AGENT-ID>')  # Supervisor Agent ID
        supervisor_alias_id = body.get('agentAliasId', '<YOUR-AGENT-ALIAS-ID>')  # Supervisor Alias ID
        
        session_variables = body.get('sessionStateVariables', {})
        session_variables['userId'] = user_id
        
        logger.info("✓ Parameters extracted:")
        logger.info(f" - User ID: {user_id}")
        logger.info(f" - Session ID: {session_id}")
        logger.info(f" - Supervisor Agent ID: {supervisor_id}")
        logger.info(f" - Supervisor Alias ID: {supervisor_alias_id}")
        logger.info(f" - Query: {query[:50]}..." if len(query) > 50 else f" - Query: {query}")
        logger.info(f" - Session Variables: {len(session_variables)} variables")
        logger.info(f" - Note: Supervisor will internally orchestrate 5 sub-agents")
        
        # Step 4: Invoke Supervisor Agent with timeout handling
        logger.info("\nSTEP 4: Invoking Supervisor Agent with Read Timeout Handling")
        logger.info("The Supervisor Agent will:")
        logger.info(" 1. Search knowledge base for relevant PDFs")
        logger.info(" 2. Orchestrate all 5 sub-agents internally")
        logger.info(" 3. Collect responses from all agents")
        logger.info(" 4. Synthesize unified response")
        logger.info(" 5. Retry on read timeout with exponential backoff")
        
        agent_response, agent_error = invoke_supervisor_agent(
            supervisor_id,
            supervisor_alias_id,
            session_id,
            query,
            session_variables,
            max_retries=3
        )
        
        if agent_error:
            logger.error(f"✗ Supervisor invocation failed: {agent_error}")
            return format_error_response(500, agent_error)
        
        logger.info("✓ Supervisor agent invocation successful")
        
        # Step 5: Store conversation in DynamoDB
        logger.info("\nSTEP 5: Storing Conversation in DynamoDB")
        store_success = store_supervisor_conversation(
            user_id,
            session_id,
            query,
            agent_response
        )
        if not store_success:
            logger.warning("⚠ Failed to store conversation, but continuing with response")
        else:
            logger.info("✓ Conversation stored successfully")
        
        # Step 6: Format and return success response
        logger.info("\nSTEP 6: Formatting Response")
        response = format_success_response(session_id, user_id, agent_response, 'supervisor')
        
        logger.info("=" * 80)
        logger.info("✓ SUPERVISOR AGENT INVOCATION COMPLETED SUCCESSFULLY")
        logger.info("=" * 80 + "\n")
        
        return response
    
    except Exception as e:
        error_msg = f"Unexpected error in lambda handler: {str(e)}"
        logger.error(error_msg)
        logger.error(traceback.format_exc())
        logger.error("=" * 80)
        logger.error("✗ SUPERVISOR AGENT INVOCATION FAILED")
        logger.error("=" * 80 + "\n")
        return format_error_response(500, error_msg)