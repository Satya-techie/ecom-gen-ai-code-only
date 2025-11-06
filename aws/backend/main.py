import boto3
import botocore.exceptions
import uvicorn
import traceback
import logging
import json
import os
import re
import hashlib
from datetime import datetime
from typing import List, Optional, Dict, Any
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from functools import lru_cache
import time
import psycopg2
from psycopg2 import sql
from langchain_openai import ChatOpenAI
from langchain.schema import HumanMessage
import openai

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Initialize FastAPI application
app = FastAPI(title="Database Schema Management API")

# Global caches for performance optimization
DESCRIPTION_CACHE = {}
QUERY_CACHE = {}

# AWS S3 and Secrets Manager configuration
S3_BUCKET_NAME = os.getenv("S3_BUCKET_NAME", "myapp-config-bucket")
S3_CONFIG_KEY = os.getenv("S3_CONFIG_KEY", "config/config.json")
S3_TABLE_KEY = os.getenv("S3_TABLE_KEY", "config/table.txt")
SECRETS_ARN = os.getenv("DB_SECRETS_ARN")

# Initialize AWS clients
s3_client = boto3.client("s3")
secrets_client = boto3.client("secretsmanager")

# Function to download and read a file from an S3 bucket
def load_s3_file(bucket: str, key: str, local_path: str) -> str:
    """
    Downloads a file from an AWS S3 bucket and reads its content.

    Args:
        bucket (str): The name of the S3 bucket.
        key (str): The key (path) of the file in the S3 bucket.
        local_path (str): The local file path where the file will be downloaded.

    Returns:
        str: The content of the downloaded file as a string.

    Raises:
        Exception: If the file cannot be downloaded from S3 or read locally.
    """
    # Attempt to download and read the file
    try:
        # Download file from S3 to local path
        s3_client.download_file(bucket, key, local_path)
        # Open and read the downloaded file
        with open(local_path, "r") as f:
            return f.read()
    # Handle S3-specific errors
    except botocore.exceptions.ClientError as e:
        # Log error with stack trace
        logger.error(f"Error downloading {key} from S3 bucket {bucket}: {str(e)}\n"+ traceback.format_exc())
        # Raise custom exception with error details
        raise Exception(f"Failed to download {key} from S3: {str(e)}")
    # Handle any unexpected errors
    except Exception as e:
        # Log unexpected error with stack trace
        logger.error(f"Unexpected error loading {key} from S3: {str(e)}\n"+ traceback.format_exc())
        # Re-raise the caught exception
        raise

# Load configuration files from S3
CONFIG_PATH = "/tmp/config.json"
TABLE_CONTEXT_PATH = "/tmp/table.txt"

logger.info(f"Loading configuration from S3 bucket {S3_BUCKET_NAME}")
# Attempt to load and validate configuration from S3
try:
    # Load configuration file from S3 and read its content
    config_content = load_s3_file(S3_BUCKET_NAME, S3_CONFIG_KEY, CONFIG_PATH)
    # Parse the JSON content into a dictionary
    CONFIG = json.loads(config_content)
    # Define required configuration keys
    required_keys = ["domains", "sql_queries", "prompts"]
    # Check for missing required keys
    missing_keys = [key for key in required_keys if key not in CONFIG]
    # Validate configuration for missing keys
    if missing_keys:
        # Log error for missing keys
        logger.error(f"Missing required keys in config.json: {', '.join(missing_keys)}")
        # Raise exception for missing keys
        raise ValueError(f"Missing required keys in config.json: {', '.join(missing_keys)}")
# Handle any errors during config loading
except Exception as e:
    # Log error with stack trace
    logger.error(f"Error loading config.json: {str(e)}\n"+ traceback.format_exc())
    # Re-raise the caught exception
    raise

logger.info(f"Loading table context from S3 bucket {S3_BUCKET_NAME}")
# Attempt to load and validate table context from S3
try:
    # Load table context file from S3 and read its content
    table_content = load_s3_file(S3_BUCKET_NAME, S3_TABLE_KEY, TABLE_CONTEXT_PATH)
    # Split content into lines
    lines = table_content.splitlines()
    # Validate file content and hash header
    if not lines or not lines[0].startswith("# HASH:"):
        # Log error for invalid or missing hash header
        logger.error("Invalid or missing table_context.txt - no hash header found")
        # Raise exception for invalid file
        raise Exception("Invalid or missing table_context.txt")
    # Join lines after header and strip whitespace
    TABLE_CONTEXT = "\n".join(lines[1:]).strip()
# Handle any errors during table context loading
except Exception as e:
    # Log error with stack trace
    logger.error(f"Error loading table_context.txt: {str(e)}\n"+ traceback.format_exc())
    # Re-raise the caught exception
    raise

# Load database credentials from AWS Secrets Manager
def get_db_credentials(secrets_arn: str) -> dict:
    """
    Retrieves database credentials stored in AWS Secrets Manager.

    Args:
        secrets_arn (str): The ARN of the secret in AWS Secrets Manager.

    Returns:
        dict: The secret credentials parsed from the secret string.

    Raises:
        Exception: If the secret cannot be retrieved or parsed.
    """
    # Attempt to retrieve and parse the secret
    try:
        # Get secret value from Secrets Manager
        response = secrets_client.get_secret_value(SecretId=secrets_arn)
        # Parse the secret string into a dictionary
        secret = json.loads(response["SecretString"])
        # Return the parsed secret
        return secret
    # Handle Secrets Manager-specific errors
    except botocore.exceptions.ClientError as e:
        # Log error with stack trace
        logger.error(f"Error retrieving secrets from Secrets Manager: {str(e)}\n"+ traceback.format_exc())
        # Raise custom exception with error details
        raise Exception(f"Failed to retrieve DB credentials: {str(e)}")
    # Handle any unexpected errors
    except Exception as e:
        # Log unexpected error with stack trace
        logger.error(f"Unexpected error retrieving secrets: {str(e)}\n"+ traceback.format_exc())
        # Re-raise the caught exception
        raise

# Pydantic model for DB configuration
class DBConfig(BaseModel):
    dbname: str
    user: str
    password: str
    host: str
    port: int

# Attempt to load and set up database configuration
logger.info(f"Loading database credentials from Secrets Manager ARN {SECRETS_ARN}")
try:
    # Retrieve database credentials from Secrets Manager
    db_secrets = get_db_credentials(SECRETS_ARN)
    # Create DBConfig instance with retrieved credentials
    db_config = DBConfig(
        dbname=db_secrets.get("dbname", "olist_ecommerce"),  # Use default dbname if not provided
        user=db_secrets["username"],
        password=db_secrets["password"],
        host=db_secrets["host"],
        port=db_secrets.get("port", "5432")  # Use default port if not provided
    )
# Handle any errors during DB configuration setup
except Exception as e:
    # Log error with stack trace
    logger.error(f"Error setting up DB configuration: {str(e)}\n"+ traceback.format_exc())
    # Re-raise the caught exception
    raise

# Configure CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:8501"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
logger.info("CORS middleware configured")


# Pydantic models
class ColumnSchema(BaseModel):
    """
    Pydantic model representing a database column's schema.

    Attributes:
        column_name (str): Name of the column.
        data_type (str): Data type of the column (e.g., 'varchar', 'integer').
        description (Optional[str]): Optional description of the column's purpose.
    """
    # Column name, required
    column_name: str
    # Column data type, required
    data_type: str
    # Optional column description
    description: Optional[str]

# Define schema for a database table
class TableSchema(BaseModel):
    """
    Pydantic model representing a database table's schema.

    Attributes:
        table_name (str): Schema-qualified table name (e.g., 'ecommerce.customers').
        table_description (Optional[str]): Optional description of the table's purpose.
        columns (List[ColumnSchema]): List of column schemas for the table.
    """
    # Schema-qualified table name, required
    table_name: str
    # Optional table description
    table_description: Optional[str]
    # List of column schemas, required
    columns: List[ColumnSchema]

# Define request model for generating table descriptions
class GenerateDescriptionRequest(BaseModel):
    """
    Pydantic model for requesting table description generation.

    Attributes:
        table_name (str): Name of the table.
        schema_name (str): Name of the schema containing the table.
        domain (str): Domain context for the table (e.g., 'ecommerce').
    """
    # Table name, required
    table_name: str
    # Schema name, required
    schema_name: str
    # Domain context, required
    domain: str

# Define request model for updating table and column descriptions
class UpdateDescriptionRequest(BaseModel):
    """
    Pydantic model for requesting updates to table and column descriptions.

    Attributes:
        schema_name (str): Name of the schema containing the table.
        table_name (str): Name of the table.
        table_description (Optional[str]): Optional new table description.
        column_descriptions (Optional[Dict]): Optional dictionary of column names to their new descriptions.
    """
    # Schema name, required
    schema_name: str
    # Table name, required
    table_name: str
    # Optional new table description
    table_description: Optional[str] = None
    # Optional dictionary of column descriptions
    column_descriptions: Optional[Dict] = None

# Define request model for processing a user query
class QueryRequest(BaseModel):
    """
    Pydantic model for requesting query processing.

    Attributes:
        query (str): User-provided query or question.
        domain (Optional[str]): Optional domain context (e.g., 'ecommerce').
        execute (Optional[bool]): Optional flag to execute the query (default: False).
    """
    # User query or question, required
    query: str
    # Optional domain context
    domain: Optional[str] = None
    # Optional flag to execute query
    execute: Optional[bool] = False

# Define request model for executing a SQL query
class ExecuteQueryRequest(BaseModel):
    """
    Pydantic model for requesting SQL query execution.

    Attributes:
        db_config (DBConfig): Database connection configuration.
        query (str): SQL query to execute.
    """
    # Database configuration, required
    db_config: DBConfig
    # SQL query, required
    query: str

# Define request model for summarizing query results
class SummarizeQueryRequest(BaseModel):
    """
    Pydantic model for requesting summarization of query results or a prompt.

    Attributes:
        results (Optional[List[Dict[str, Any]]]): Optional list of query results as dictionaries.
        prompt (Optional[str]): Optional custom prompt for summarization.
        user_question (Optional[str]): Optional original user question for context.
        rephrased_question (Optional[str]): Optional rephrased question for context.
    """
    # Optional query results
    results: Optional[List[Dict[str, Any]]] = None
    # Optional custom summarization prompt
    prompt: Optional[str] = None
    # Optional original user question
    user_question: Optional[str] = None
    # Optional rephrased question
    rephrased_question: Optional[str] = None


# Database connection function with caching
@lru_cache(maxsize=10)
def get_db_connection():
    """
    Establishes a connection to the database using psycopg2 with connection caching.

    Returns:
        psycopg2.connection: A database connection object.

    Raises:
        HTTPException: If the database connection fails, with a 500 status code.
    """
    # Attempt to establish database connection
    try:
        # Create connection using DBConfig parameters
        conn = psycopg2.connect(
            dbname=db_config.dbname,
            user=db_config.user,
            password=db_config.password,
            host=db_config.host,
            port=db_config.port
        )
        # Return the established connection
        return conn
    # Handle any connection errors
    except Exception as e:
        # Log error with stack trace
        logger.error(f"Database connection error: {str(e)}\n"+ traceback.format_exc())
        # Raise HTTPException with error details
        raise HTTPException(status_code=500, detail="Database connection failed")

# Utility functions
def get_cache_key(func_name: str, *args) -> str:
    """
    Generate a unique cache key for function calls based on function name and arguments.

    Args:
        func_name (str): Name of the function for which the cache key is generated.
        *args: Variable positional arguments to include in the cache key.

    Returns:
        str: A unique MD5 hash string representing the cache key.

    Raises:
        TypeError: If inputs cannot be serialized for hashing.
    """
    # Log debug information for cache key generation
    logger.debug(f"Generating cache key for function: {func_name} with args: {args}")
    # Attempt to generate cache key
    try:
        # Create MD5 hash from function name and arguments
        cache_key = hashlib.md5(f"{func_name}_{str(args)}".encode()).hexdigest()
        # Log the generated cache key
        logger.debug(f"Generated cache key: {cache_key}")
        # Return the cache key
        return cache_key
    # Handle serialization errors
    except TypeError as e:
        # Log error with stack trace
        logger.error(f"TypeError in get_cache_key: {str(e)}\n"+ traceback.format_exc())
        # Raise custom TypeError with error details
        raise TypeError(f"Invalid input for cache key generation: {str(e)}")


# Cached function to create an LLM client
@lru_cache(maxsize=128)
def get_llm_client() -> ChatOpenAI:
    """
    Create and cache an LLM client for interacting with OpenAI's API.

    Returns:
        ChatOpenAI: Configured LangChain ChatOpenAI client.

    Raises:
        HTTPException: If the OPENAI_API_KEY environment variable is not set.
    """
    # Log the start of LLM client creation
    logger.info("Creating LLM client")
    # Retrieve OpenAI API key from environment variables
    openai_api_key = os.getenv("OPENAI_API_KEY")
    # Validate API key existence
    if not openai_api_key:
        # Log error for missing API key
        logger.error("OPENAI_API_KEY environment variable not set")
        # Raise HTTPException for missing API key
        raise HTTPException(status_code=500, detail="OPENAI_API_KEY environment variable not set")
    # Initialize LangChain ChatOpenAI client with specified parameters
    client = ChatOpenAI(model_name="gpt-4-turbo", seed=42, temperature=0.0)
    # Log successful client creation
    logger.info("LLM client created successfully")
    # Return the configured client
    return client


# Function to parse JSON from LLM responses
def parse_llm_json_response(response_content: str) -> dict:
    """
    Parse JSON content from LLM responses, handling multi-line SQL and code blocks.

    Args:
        response_content (str): Raw response content from the LLM.

    Returns:
        dict: Parsed JSON content as a dictionary.

    Raises:
        HTTPException: If JSON parsing fails or no valid JSON is found.
    """
    # Log initial parsing attempt
    logger.debug(f"Parsing LLM JSON response: {response_content[:200]}...")
    # Look for JSON within markdown code block
    json_match = re.search(r'```json\n(\{.*?\})\n```', response_content, re.DOTALL)

    if json_match:
        # Extract JSON string
        json_str = json_match.group(1)
        logger.debug(f"Found JSON in code block: {json_str[:100]}...")

        try:
            # Helper function to escape newlines in SQL values
            def escape_sql_newlines(match):
                key = match.group(1)
                value = match.group(2)
                # Escape special characters for JSON compatibility
                escaped_value = value.replace('\n', '\\n').replace('\r', '\\r').replace('\t', '\\t').replace('"', '\\"')
                return f'"{key}": "{escaped_value}"'

            # Apply escaping to multi-line values
            pattern = r'"([^"]+)":\s*"([^"]*(?:\n[^"]*)*)"'
            cleaned_json_str = re.sub(pattern, escape_sql_newlines, json_str, flags=re.DOTALL)
            logger.debug(f"Cleaned JSON: {cleaned_json_str[:200]}...")
            # Parse cleaned JSON
            result = json.loads(cleaned_json_str)
            logger.debug("Successfully parsed cleaned JSON from code block")

            # Restore original control characters
            for key, value in result.items():
                if isinstance(value, str) and ('\\n' in value or '\\t' in value):
                    result[key] = value.replace('\\n', '\n').replace('\\r', '\r').replace('\\t', '\t').replace('\\"',
                                                                                                               '"')

            return result

        except json.JSONDecodeError as e:
            # Log JSON parsing failure
            logger.warning(f"Failed to parse cleaned JSON: {str(e)}")
            try:
                # Fallback: manually extract specific fields
                result = {}
                fields_to_extract = ['query', 'final_query', 'error', 'decomposition_needed', 'sub_questions',
                                     'sub_queries']

                for field in fields_to_extract:
                    # Extract quoted string values
                    field_pattern = rf'"{field}":\s*"([^"]*(?:\n[^"]*)*)"'
                    field_match = re.search(field_pattern, json_str, re.DOTALL)
                    if field_match:
                        result[field] = field_match.group(1)
                    else:
                        # Handle unquoted values (e.g., booleans, arrays)
                        field_pattern_unquoted = r'"' + field + r'":\s*([^,\}]+)'
                        field_match_unquoted = re.search(field_pattern_unquoted, json_str)
                        if field_match_unquoted:
                            value = field_match_unquoted.group(1).strip()
                            if value == 'true':
                                result[field] = True
                            elif value == 'false':
                                result[field] = False
                            elif value.startswith('[') and value.endswith(']'):
                                try:
                                    result[field] = json.loads(value)
                                except:
                                    result[field] = value
                            else:
                                result[field] = value

                if result:
                    # Log successful manual extraction
                    logger.debug("Successfully parsed JSON using manual extraction")
                    return result
                # Raise error if no fields extracted
                raise json.JSONDecodeError("No fields extracted", json_str, 0)

            except Exception as e2:
                # Log manual extraction failure
                logger.error(f"Manual extraction failed: {str(e2)}\n" + traceback.format_exc())
                # Raise HTTPException for parsing failure
                raise HTTPException(status_code=500, detail=f"Error parsing LLM response: {str(e)}")

    else:
        # Try parsing response content directly as JSON
        try:
            result = json.loads(response_content)
            logger.debug("Successfully parsed JSON directly")
            return result
        except json.JSONDecodeError as e:
            # Log failure to find valid JSON
            logger.error(f"No valid JSON found in LLM response: {response_content[:200]}...\n" + traceback.format_exc())
            # Raise HTTPException for invalid JSON
            raise HTTPException(status_code=500, detail="No valid JSON found in LLM response")

# Function to create an audit table in the database
def create_audit_table(db_config: DBConfig) -> None:
    """
    Create an audit table in the database if it doesn't exist to track schema changes.

    Args:
        db_config (DBConfig): Database connection configuration.

    Raises:
        HTTPException: If the database operation fails.
    """
    # Log the start of audit table creation
    logger.info("Creating audit table if it doesn't exist")
    # Initialize connection and cursor variables
    conn = None
    cursor = None
    try:
        # Establish database connection using provided configuration
        conn = psycopg2.connect(**db_config.dict())
        # Create a cursor for executing queries
        cursor = conn.cursor()
        # Define SQL query to create audit table if it doesn't exist
        create_table_query = """
        CREATE TABLE IF NOT EXISTS ecommerce.schema_audit (
            id SERIAL PRIMARY KEY,
            table_name VARCHAR(255) NOT NULL,
            event_type VARCHAR(50) NOT NULL,
            changes JSONB NOT NULL,
            event_date TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
        );
        """
        # Execute the create table query
        cursor.execute(create_table_query)
        # Commit the transaction
        conn.commit()
        # Log successful table creation or verification
        logger.info("Audit table created/verified successfully")
    # Handle database-specific errors
    except psycopg2.Error as e:
        # Log error with stack trace
        logger.error(f"Database error creating audit table: {str(e)}\n"+ traceback.format_exc())
        # Raise HTTPException with error details
        raise HTTPException(status_code=500, detail=f"Database error creating audit table: {str(e)}")
    # Ensure resources are cleaned up
    finally:
        # Close cursor if it exists
        if cursor:
            cursor.close()
        # Close connection if it exists
        if conn:
            conn.close()
        # Log resource cleanup
        logger.debug("Database connection closed")


# Function to fetch audit logs from the database
def fetch_audit_logs(db_config: DBConfig, limit: int = 100, offset: int = 0) -> dict:
    """
    Fetch audit logs from the schema_audit table with pagination.

    Args:
        db_config (DBConfig): Database connection configuration.
        limit (int, optional): Maximum number of logs to return. Defaults to 100.
        offset (int, optional): Offset for pagination. Defaults to 0.

    Returns:
        dict: Dictionary containing audit logs and total count.

    Raises:
        HTTPException: If the database operation fails.
    """
    # Log the start of audit log fetching
    logger.info(f"Fetching audit logs with limit={limit}, offset={offset}")
    # Initialize connection and cursor variables
    conn = None
    cursor = None
    try:
        # Establish database connection using provided configuration
        conn = psycopg2.connect(**db_config.dict())
        # Create a cursor for executing queries
        cursor = conn.cursor()
        # Define SQL query to fetch audit logs with pagination
        query = """
        SELECT id, table_name, event_type, changes, event_date
        FROM ecommerce.schema_audit
        ORDER BY event_date DESC
        LIMIT %s OFFSET %s;
        """
        # Execute the query with limit and offset parameters
        cursor.execute(query, (limit, offset))
        # Fetch all query results
        results = cursor.fetchall()
        # Get column names from cursor description
        columns = [desc[0] for desc in cursor.description]
        # Format results as a list of dictionaries
        formatted_results = [dict(zip(columns, row)) for row in results]

        # Execute query to get total count of audit logs
        cursor.execute("SELECT COUNT(*) FROM ecommerce.schema_audit;")
        # Retrieve total count
        total_count = cursor.fetchone()[0]
        # Log the number of retrieved logs and total count
        logger.info(f"Retrieved {len(formatted_results)} audit logs, total: {total_count}")
        # Return results and total count
        return {"logs": formatted_results, "total_count": total_count}
    # Handle database-specific errors
    except psycopg2.Error as e:
        # Log error with stack trace
        logger.error(f"Database error fetching audit logs: {str(e)}\n"+ traceback.format_exc())
        # Raise HTTPException with error details
        raise HTTPException(status_code=500, detail=f"Database error fetching audit logs: {str(e)}")
    # Ensure resources are cleaned up
    finally:
        # Close cursor if it exists
        if cursor:
            cursor.close()
        # Close connection if it exists
        if conn:
            conn.close()
        # Log resource cleanup
        logger.debug("Database connection closed")


# Cached function to fetch table schema, description, and sample data
@lru_cache(maxsize=128)
def fetch_table_schema_cached(db_config_str: str, schema_name: str, table_name: str) -> tuple:
    """
    Fetch table schema, description, and sample data with caching.

    Args:
        db_config_str (str): JSON-serialized database configuration.
        schema_name (str): Name of the schema containing the table.
        table_name (str): Name of the table to fetch.

    Returns:
        tuple: (schema: List[dict], table_description: str, sample_data: List[dict])

    Raises:
        HTTPException: If the database operation fails or table is invalid.
    """
    # Log debug information for schema fetch
    logger.debug(f"Fetching cached table schema for {schema_name}.{table_name}")
    # Parse JSON-serialized database configuration
    db_config = json.loads(db_config_str)
    # Initialize connection and cursor variables
    conn = None
    cursor = None
    try:
        # Establish database connection using provided configuration
        conn = psycopg2.connect(**db_config)
        # Create a cursor for executing queries
        cursor = conn.cursor()
        # Execute query to fetch table schema
        cursor.execute(CONFIG["sql_queries"]["schema_query"], (schema_name, table_name))
        # Fetch schema results
        schema_results = cursor.fetchall()
        # Format schema results into a list of dictionaries
        schema = [
            {"column_name": col, "data_type": dtype, "description": desc if desc else None, "sample_values": []}
            for col, dtype, desc in schema_results
        ]

        # Execute query to fetch table description
        cursor.execute(CONFIG["sql_queries"]["table_description_query"], (schema_name, table_name))
        # Fetch description result
        result = cursor.fetchone()
        # Store table description or None if not found
        table_description = result[0] if result else None

        # Define query to fetch sample data (limited to 3 rows)
        sample_query = f'SELECT * FROM "{schema_name}"."{table_name}" LIMIT 3'
        # Execute sample data query
        cursor.execute(sample_query)
        # Fetch sample data rows
        rows = cursor.fetchall()
        # Get column names from cursor description
        columns = [desc[0] for desc in cursor.description]
        # Format sample data as a list of dictionaries
        sample_data = [dict(zip(columns, row)) for row in rows]

        # Populate sample values for each column in schema
        for col_entry in schema:
            col_name = col_entry["column_name"]
            col_entry["sample_values"] = [row.get(col_name) for row in sample_data if col_name in row]

        # Log successful schema retrieval
        logger.info(f"Retrieved schema for {schema_name}.{table_name}: {len(schema)} columns")
        # Return schema, description, and sample data
        return schema, table_description, sample_data
    # Handle database-specific errors
    except psycopg2.Error as e:
        # Log error with stack trace
        logger.error(f"Database error fetching schema for {schema_name}.{table_name}: {str(e)}\n"+ traceback.format_exc())
        # Raise HTTPException with error details
        raise HTTPException(status_code=500, detail=f"Database error fetching schema: {str(e)}")
    # Ensure resources are cleaned up
    finally:
        # Close cursor if it exists
        if cursor:
            cursor.close()
        # Close connection if it exists
        if conn:
            conn.close()
        # Log resource cleanup
        logger.debug("Database connection closed")


# Wrapper function to fetch table schema using cached function
def fetch_table_schema(db_config: DBConfig, schema_name: str, table_name: str) -> tuple:
    """
    Wrapper for fetching table schema using cached function.

    Args:
        db_config (DBConfig): Database connection configuration.
        schema_name (str): Name of the schema containing the table.
        table_name (str): Name of the table to fetch.

    Returns:
        tuple: (schema: List[dict], table_description: str, sample_data: List[dict])

    Raises:
        HTTPException: If the database operation fails.
    """
    # Log debug information for schema fetch
    logger.debug(f"Fetching table schema for {schema_name}.{table_name}")
    # Validate schema and table names
    if not schema_name or not table_name:
        # Log error for empty schema or table name
        logger.error("Schema name or table name is empty")
        # Raise HTTPException for invalid input
        raise HTTPException(status_code=400, detail="Schema name and table name cannot be empty")
    # Call cached schema fetch function with serialized config
    result = fetch_table_schema_cached(json.dumps(db_config.dict(), sort_keys=True), schema_name, table_name)
    # Log completion of schema fetch
    logger.debug(f"Schema fetch completed for {schema_name}.{table_name}")
    # Return the fetched schema, description, and sample data
    return result


# Function to validate columns in a SQL query against specified tables
def validate_columns(db_config: DBConfig, query: str, tables: List[str]) -> dict:
    """
    Validate that all columns referenced in a query exist in the specified tables.

    Args:
        db_config (DBConfig): Database connection configuration.
        query (str): SQL query to validate.
        tables (List[str]): List of schema-qualified table names (e.g., 'ecommerce.customers').

    Returns:
        dict: Validation result with 'valid' boolean and optional 'missing_columns' and 'suggestion'.

    Raises:
        HTTPException: If the database operation fails.
    """
    # Log the start of column validation
    logger.info(f"Validating columns for query against tables: {tables}")
    # Check for empty query or tables list
    if not query or not tables:
        # Log error for empty input
        logger.error("Query or tables list is empty")
        # Return validation failure with suggestion
        return {"valid": False, "suggestion": "Query and tables list cannot be empty"}

    try:
        # Initialize set to store all valid column names
        all_valid_columns = set()
        # Initialize dictionary to store columns for each table
        table_columns = {}
        # Fetch schema for each table
        for table in tables:
            # Split table into schema and table name
            schema_name, table_name = table.split('.')
            # Fetch table schema
            schema, _, _ = fetch_table_schema(db_config, schema_name, table_name)
            # Collect column names (lowercase) for the table
            table_column_set = {col["column_name"].lower() for col in schema}
            table_columns[table] = table_column_set
            # Add to set of all valid columns
            all_valid_columns.update(table_column_set)

        # Extract all identifiers from the query
        found_identifiers = set(re.findall(r'\b([a-zA-Z_][a-zA-Z0-9_]*)\b', query.lower()))
        # Define common SQL keywords to exclude
        sql_keywords = {
            'select', 'from', 'where', 'and', 'or', 'avg', 'count', 'sum', 'max', 'min',
            'group', 'by', 'order', 'having', 'limit', 'distinct', 'as', 'join', 'inner',
            'left', 'right', 'outer', 'on', 'union', 'case', 'when', 'then', 'else', 'end',
            'with', 'asc', 'desc', 'null', 'not', 'is', 'in', 'exists', 'like', 'between',
            'date_trunc', 'lag', 'over', 'window', 'partition', 'row_number', 'rank',
            'dense_rank', 'first_value', 'last_value', 'lead', 'extract', 'cast', 'coalesce',
            'nullif', 'greatest', 'least', 'abs', 'ceil', 'floor', 'round', 'trunc',
            'month', 'year', 'day', 'hour', 'minute', 'second', 'now', 'current_date',
            'current_time', 'current_timestamp', 'interval', 'true', 'false'
        }

        # Extract table names and schema names from tables list
        table_names = {table.split('.')[1].lower() for table in tables}
        table_names.update({table.split('.')[0].lower() for table in tables})
        # Initialize set for table aliases
        table_aliases = set()
        # Define patterns to extract aliases from FROM and JOIN clauses
        alias_patterns = [
            r'FROM\s+\w+\.\w+\s+([a-zA-Z_][a-zA-Z0-9_]*)',
            r'JOIN\s+\w+\.\w+\s+([a-zA-Z_][a-zA-Z0-9_]*)',
        ]
        # Extract aliases from query
        for pattern in alias_patterns:
            aliases = re.findall(pattern, query, re.IGNORECASE)
            table_aliases.update([alias.lower() for alias in aliases])

        # Identify potential columns by excluding keywords, table names, and aliases
        potential_columns = found_identifiers - sql_keywords - table_names - table_aliases
        # Extract string literals to exclude from potential columns
        string_literals = set(re.findall(r"'([^']*)'", query.lower()))
        potential_columns = potential_columns - string_literals

        # Identify missing columns
        missing_columns = potential_columns - all_valid_columns
        # Filter out specific calculated fields and single-character identifiers
        actual_missing = {col for col in missing_columns if
                          col not in ['total_sales', 'number_of_orders', 'sales_difference',
                                      'previous_month_sales'] and len(col) > 1}

        # Check if any columns are missing
        if actual_missing:
            # Log warning for missing columns
            logger.warning(f"Validation failed - missing columns: {actual_missing}")
            # Return validation failure with missing columns and suggestion
            return {
                "valid": False,
                "missing_columns": list(actual_missing),
                "suggestion": f"Columns {actual_missing} not found in tables {tables}. Available columns: {dict(table_columns)}"
            }

        # Log successful validation
        logger.info("Column validation passed")
        # Return successful validation result
        return {"valid": True}
    # Handle database-specific errors
    except psycopg2.Error as e:
        # Log error with stack trace
        logger.error(f"Database error validating columns: {str(e)}\n"+ traceback.format_exc())
        # Raise HTTPException with error details
        raise HTTPException(status_code=500, detail=f"Database error validating columns: {str(e)}\n"+ traceback.format_exc())
    # Handle unexpected errors
    except Exception as e:
        # Log error with stack trace
        logger.error(f"Error validating columns: {str(e)}\n"+ traceback.format_exc())
        # Return validation failure with error suggestion
        return {"valid": False, "suggestion": f"Error validating columns: {str(e)}"}


# Function to update table and column descriptions
def update_descriptions(db_config: DBConfig, schema_name: str, table_name: str,
                        table_description: Optional[str], column_descriptions: Optional[Dict]) -> Dict:
    """
    Update table and column descriptions in the database and log changes in the audit table.

    Args:
        db_config (DBConfig): Database connection configuration.
        schema_name (str): Name of the schema containing the table.
        table_name (str): Name of the table to update.
        table_description (Optional[str]): New table description, if provided.
        column_descriptions (Optional[Dict]): Dictionary of column names to their new descriptions.

    Returns:
        Dict: Status of the update operation with message and any failed updates.

    Raises:
        HTTPException: If database operations fail or invalid input is provided.
    """
    # Log the start of description update
    logger.info(f"Updating descriptions for {schema_name}.{table_name}")
    # Validate schema and table names
    if not schema_name or not table_name:
        # Log error for empty schema or table name
        logger.error("Schema name or table name is empty")
        # Raise HTTPException for invalid input
        raise HTTPException(status_code=400, detail="Schema name and table name cannot be empty")

    # Initialize connection and cursor
    conn = None
    cursor = None
    try:
        # Establish database connection and disable autocommit
        conn = psycopg2.connect(**db_config.dict())
        conn.autocommit = False
        cursor = conn.cursor()
        # Ensure audit table exists
        create_audit_table(db_config)

        # Fetch current schema and table description
        current_schema, current_table_description, _ = fetch_table_schema(db_config, schema_name, table_name)
        # Map current column descriptions
        current_column_descriptions = {col["column_name"]: col["description"] for col in current_schema}
        # Log current table and column description status
        logger.debug(f"Current table description: {'Yes' if current_table_description else 'No'}")
        logger.debug(
            f"Current column descriptions count: {len([d for d in current_column_descriptions.values() if d])}")

        # Track changes and failed updates
        changes_made = False
        failed_updates = []

        # Update table description if provided and different
        if table_description and table_description != current_table_description:
            # Log table description update attempt
            logger.info(f"Updating table description for {schema_name}.{table_name}")
            try:
                # Construct and execute table comment query
                query = sql.SQL("COMMENT ON TABLE {}.{} IS %s;").format(
                    sql.Identifier(schema_name),
                    sql.Identifier(table_name)
                )
                cursor.execute(query, (table_description,))
                conn.commit()

                # Verify table description update
                verify_cursor = conn.cursor()
                verify_query = """
                SELECT obj_description(c.oid)
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = %s AND c.relname = %s
                """
                verify_cursor.execute(verify_query, (schema_name, table_name))
                new_desc = verify_cursor.fetchone()
                new_desc = new_desc[0] if new_desc else None
                verify_cursor.close()

                if new_desc == table_description:
                    # Log successful verification
                    logger.info("Table description update verified successfully")
                    # Prepare audit log entry
                    audit_changes = {
                        "old_description": current_table_description,
                        "new_description": table_description
                    }
                    # Insert audit log entry
                    cursor.execute(
                        """
                        INSERT INTO ecommerce.schema_audit (table_name, event_type, changes, event_date)
                        VALUES (%s, %s, %s, %s);
                        """,
                        (f"{schema_name}.{table_name}", "UPDATE_TABLE_DESCRIPTION", json.dumps(audit_changes),
                         datetime.now())
                    )
                    conn.commit()
                    changes_made = True
                else:
                    # Log verification failure
                    logger.error(
                        f"Table description update failed - expected: {table_description[:50]}..., got: {new_desc[:50] if new_desc else 'None'}")
                    failed_updates.append("Table description update failed")
            except psycopg2.Error as e:
                # Log database error and rollback
                logger.error(f"Database error updating table description: {str(e)}\n"+ traceback.format_exc())
                conn.rollback()
                failed_updates.append(f"Table description: {str(e)}")

        # Update column descriptions if provided
        if column_descriptions:
            # Log column description update attempt
            logger.info(f"Processing {len(column_descriptions)} column description updates")
            # Validate column_descriptions is a dictionary
            if not isinstance(column_descriptions, dict):
                # Log error for invalid input
                logger.error("Column descriptions must be a dictionary")
                # Raise HTTPException for invalid input
                raise HTTPException(status_code=400, detail="Column descriptions must be a dictionary")

            for column_name, description in column_descriptions.items():
                # Validate column name
                if not column_name or not isinstance(column_name, str):
                    # Log error for invalid column name
                    logger.error(f"Invalid column name: {column_name}")
                    failed_updates.append(f"Invalid column name: {column_name}")
                    continue

                # Check if column exists in table
                if column_name not in current_column_descriptions:
                    # Log error for non-existent column
                    logger.error(f"Column {column_name} does not exist in table {schema_name}.{table_name}")
                    failed_updates.append(f"Column {column_name} does not exist")
                    continue

                # Check if description update is needed
                current_desc = current_column_descriptions.get(column_name)
                if description == current_desc:
                    # Log no change needed
                    logger.debug(f"No change needed for column {column_name}")
                    continue

                try:
                    # Verify column exists in database
                    check_column_query = """
                    SELECT EXISTS (
                        SELECT 1 
                        FROM pg_attribute a
                        JOIN pg_class c ON a.attrelid = c.oid
                        JOIN pg_namespace n ON c.relnamespace = n.oid
                        WHERE n.nspname = %s
                        AND c.relname = %s
                        AND a.attname = %s
                        AND a.attnum > 0
                        AND NOT a.attisdropped
                    )
                    """
                    cursor.execute(check_column_query, (schema_name, table_name, column_name))
                    column_exists = cursor.fetchone()[0]

                    if not column_exists:
                        # Log error for non-existent column
                        logger.error(f"Column {column_name} not found in database")
                        failed_updates.append(f"Column {column_name} not found in database")
                        continue

                    # Construct and execute column comment query
                    query = sql.SQL("COMMENT ON COLUMN {}.{}.{} IS %s;").format(
                        sql.Identifier(schema_name),
                        sql.Identifier(table_name),
                        sql.Identifier(column_name)
                    )
                    cursor.execute(query, (description,))
                    conn.commit()

                    # Verify column description update
                    verify_cursor = conn.cursor()
                    verify_query = """
                    SELECT col_description(c.oid, a.attnum)
                    FROM pg_class c
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    JOIN pg_attribute a ON a.attrelid = c.oid
                    WHERE n.nspname = %s 
                    AND c.relname = %s
                    AND a.attname = %s
                    """
                    verify_cursor.execute(verify_query, (schema_name, table_name, column_name))
                    result = verify_cursor.fetchone()
                    new_desc = result[0] if result else None
                    verify_cursor.close()

                    if new_desc == description:
                        # Log successful column description update
                        logger.info(f"Column description update verified for {column_name}")
                        # Prepare audit log entry
                        audit_changes = {
                            "column_name": column_name,
                            "old_description": current_desc,
                            "new_description": description
                        }
                        # Insert audit log entry
                        cursor.execute(
                            """
                            INSERT INTO ecommerce.schema_audit (table_name, event_type, changes, event_date)
                            VALUES (%s, %s, %s, %s);
                            """,
                            (f"{schema_name}.{table_name}", "UPDATE_COLUMN_DESCRIPTION",
                             json.dumps(audit_changes), datetime.now())
                        )
                        conn.commit()
                        changes_made = True
                    else:
                        # Log verification failure
                        logger.error(f"Column {column_name} description update verification failed")
                        failed_updates.append(f"Column {column_name} verification failed")
                except psycopg2.Error as e:
                    # Log database error and rollback
                    logger.error(f"Database error updating column {column_name}: {str(e)}\n"+ traceback.format_exc())
                    conn.rollback()
                    failed_updates.append(f"Column {column_name}: {str(e)}")

        # Clear cache if changes were made
        if changes_made:
            # Log cache clearing
            logger.debug("Clearing cached table schema")
            fetch_table_schema_cached.cache_clear()
            # Log successful cache clearing
            logger.info("All changes committed and cache cleared")

        # Return appropriate status based on update results
        if failed_updates:
            return {
                "status": "partial_success" if changes_made else "error",
                "message": f"{'Some' if changes_made else 'Failed to update'} descriptions for {schema_name}.{table_name}",
                "failed_updates": failed_updates
            }
        elif changes_made:
            return {"status": "success", "message": f"All descriptions updated for {schema_name}.{table_name}"}
        else:
            return {"status": "success", "message": "No changes needed"}
    # Handle database-specific errors
    except psycopg2.Error as e:
        # Log error with stack trace
        logger.error(f"Database error updating descriptions: {str(e)}\n"+ traceback.format_exc())
        if conn:
            conn.rollback()
        # Raise HTTPException with error details
        raise HTTPException(status_code=500, detail=f"Database error updating descriptions: {str(e)}")
    # Handle unexpected errors
    except Exception as e:
        # Log error with stack trace
        logger.error(f"Unexpected error updating descriptions: {str(e)}\n"+ traceback.format_exc())
        if conn:
            conn.rollback()
        # Raise HTTPException with error details
        raise HTTPException(status_code=500, detail=f"Unexpected error updating descriptions: {str(e)}")
    # Ensure resources are cleaned up
    finally:
        # Close cursor if it exists
        if cursor:
            cursor.close()
        # Close connection if it exists
        if conn:
            conn.close()
        # Log resource cleanup
        logger.debug("Database connection closed")


# Function to execute a SQL query and return formatted results
def execute_query(db_config: DBConfig, query: str, tables: List[str]) -> dict:
    """
    Execute a SQL query against the database and return formatted results.

    Args:
        db_config (DBConfig): Database connection configuration.
        query (str): SQL query to execute.
        tables (List[str]): List of schema-qualified table names referenced in the query.

    Returns:
        dict: Query results as a list of dictionaries.

    Raises:
        HTTPException: If the query execution fails or is invalid.
    """
    # Log the start of query execution
    logger.info(f"Executing query against tables: {tables}")
    # Validate query and tables list
    if not query or not tables:
        # Log error for empty query or tables
        logger.error("Query or tables list is empty")
        # Raise HTTPException for invalid input
        raise HTTPException(status_code=400, detail="Query and tables list cannot be empty")

    # Initialize connection and cursor variables
    conn = None
    cursor = None
    try:
        # Establish database connection
        conn = psycopg2.connect(**db_config.dict())
        # Create cursor for query execution
        cursor = conn.cursor()
        # Execute the SQL query
        cursor.execute(query)
        # Fetch all results
        results = cursor.fetchall()
        # Extract column names from cursor description
        columns = [desc[0] for desc in cursor.description] if cursor.description else []
        # Format results as a list of dictionaries
        formatted_results = [dict(zip(columns, row)) for row in results]
        # Log successful execution and row count
        logger.info(f"Query executed successfully, retrieved {len(formatted_results)} rows")
        # Return formatted results
        return {"results": formatted_results}
    # Handle database-specific errors
    except psycopg2.Error as e:
        # Log error with stack trace
        logger.error(f"Database error executing query: {str(e)}\n"+ traceback.format_exc())
        # Raise HTTPException with error details
        raise HTTPException(status_code=500, detail=f"Database error executing query: {str(e)}")
    # Ensure resources are cleaned up
    finally:
        # Close cursor if it exists
        if cursor:
            cursor.close()
        # Close connection if it exists
        if conn:
            conn.close()
        # Log resource cleanup
        logger.debug("Database connection closed")


# Function to summarize query results using an LLM
def summarize_results(results: List[dict], prompt: Optional[str] = None,
                     user_question: Optional[str] = None, rephrased_question: Optional[str] = None) -> str:
    """
    Summarize query results using an LLM, with optional custom prompt or question context.

    Args:
        results (List[dict]): Query results to summarize.
        prompt (Optional[str]): Custom prompt for summarization, if provided.
        user_question (Optional[str]): Original user question for context.
        rephrased_question (Optional[str]): Rephrased question for context.

    Returns:
        str: Summarized text of the query results.

    Raises:
        HTTPException: If summarization fails or inputs are invalid.
    """
    # Log the start of summarization
    logger.info(f"Summarizing {len(results)} results")
    # Validate input
    if not results and not prompt:
        # Log error for missing input
        logger.error("Neither results nor prompt provided for summarization")
        # Raise HTTPException for invalid input
        raise HTTPException(status_code=422, detail="Either 'results' or 'prompt' must be provided")

    try:
        # Get LLM client
        llm = get_llm_client()
        # Use custom prompt if provided
        if prompt:
            summary_prompt = prompt
        else:
            # Limit results to 100 for performance
            limited_results = results[:100] if len(results) > 100 else results
            # Build question context
            question_context = ""
            if user_question:
                question_context += f"Original User Question: {user_question}\n"
            if rephrased_question:
                question_context += f"Rephrased Question: {rephrased_question}\n"

            # Construct default summarization prompt
            summary_prompt = f"""
            {question_context}
            Query Results: {json.dumps(limited_results, indent=2, default=str)}

            Analyze the query results in the context of the user's question and provide insights that directly answer their question:

            - If the question is about trends (going up/down, increasing/decreasing), analyze the data chronologically and identify patterns, trends, or changes over time.
            - If the question is about comparisons, highlight the differences and what they mean.
            - If the question is about performance or metrics, focus on the key performance indicators and what they reveal.
            - If the question asks "why" something is happening, look for patterns, correlations, or anomalies in the data that could explain the phenomenon.

            Key Analysis Points:
            - Total number of records: {len(results)}
            - Identify trends, patterns, or significant changes in the data
            - Highlight any outliers or notable data points
            - Connect the findings directly to the user's question
            - If asking about decline/growth, show the progression over time
            - Provide actionable insights or explanations based on the data

            Structure your response to:
            1. Directly address the user's question first
            2. Support your answer with specific data points from the results
            3. Highlight the most important insights
            4. Keep it concise but comprehensive

            Return the summary as plain text that clearly answers the user's question.
            """

        # Invoke LLM with the prompt
        response = llm.invoke([HumanMessage(content=summary_prompt)])
        # Extract and clean the summary
        summary = response.content.strip()
        # Log successful summarization
        logger.info("Summarization completed successfully")
        # Return the summary
        return summary
    # Handle any errors during summarization
    except Exception as e:
        # Log error with stack trace
        logger.error(f"Error summarizing results: {str(e)}\n"+ traceback.format_exc())
        # Raise HTTPException with error details
        raise HTTPException(status_code=500, detail=f"Error summarizing results: {str(e)}")


# Function to generate a table description using an LLM
def generate_table_description(table_name: str, schema_name: str, domain: str) -> str:
    """
    Generate a description for a database table using an LLM.

    Args:
        table_name (str): Name of the table.
        schema_name (str): Name of the schema containing the table.
        domain (str): Domain context for the table (e.g., 'ecommerce').

    Returns:
        str: Generated table description.

    Raises:
        HTTPException: If description generation fails or inputs are invalid.
    """
    # Log the start of table description generation
    logger.info(f"Generating table description for {schema_name}.{table_name} in domain {domain}")
    # Validate inputs
    if not table_name or not schema_name or not domain:
        # Log error for empty inputs
        logger.error("Table name, schema name, or domain is empty")
        # Raise HTTPException for invalid input
        raise HTTPException(status_code=400, detail="Table name, schema name, and domain cannot be empty")

    # Generate cache key
    cache_key = get_cache_key("table_desc", table_name, schema_name, domain)
    # Check cache for existing description
    if cache_key in DESCRIPTION_CACHE:
        # Log cache hit
        logger.info(f"Using cached table description for {schema_name}.{table_name}")
        # Return cached description
        return DESCRIPTION_CACHE[cache_key]

    try:
        # Get LLM client
        llm = get_llm_client()
        # Get domain context from config
        domain_context = CONFIG["domains"].get(domain, {}).get("context", "No domain context available")
        # Format prompt with domain, schema, and table information
        prompt = CONFIG["prompts"]["table_description"].format(
            domain_context=domain_context,
            schema_name=schema_name,
            table_name=table_name
        )
        # Invoke LLM to generate description
        response = llm.invoke([HumanMessage(content=prompt)])
        # Clean the response
        description = response.content.strip()
        # Cache the description
        DESCRIPTION_CACHE[cache_key] = description
        # Log successful generation and caching
        logger.info(f"Table description generated and cached for {schema_name}.{table_name}")
        # Return the description
        return description
    # Handle any errors during generation
    except Exception as e:
        # Log error with stack trace
        logger.error(f"Error generating table description: {str(e)}\n"+ traceback.format_exc())
        # Raise HTTPException with error details
        raise HTTPException(status_code=500, detail=f"Error generating table description: {str(e)}")


# Function to generate a column description using an LLM
def generate_column_description(table_description: str, column_name: str, data_type: str, table_name: str,
                               schema_name: str, domain: str, sample_data: List[Any]) -> str:
    """
    Generate a description for a database column using an LLM.

    Args:
        table_description (str): Description of the table containing the column.
        column_name (str): Name of the column.
        data_type (str): Data type of the column.
        table_name (str): Name of the table.
        schema_name (str): Name of the schema containing the table.
        domain (str): Domain context for the table.
        sample_data (List[Any]): Sample values for the column.

    Returns:
        str: Generated column description.

    Raises:
        HTTPException: If description generation fails or inputs are invalid.
    """
    # Log the start of column description generation
    logger.info(f"Generating column description for {schema_name}.{table_name}.{column_name}")
    # Validate inputs
    if not column_name or not table_name or not schema_name or not domain:
        # Log error for empty inputs
        logger.error("Column name, table name, schema name, or domain is empty")
        # Raise HTTPException for invalid input
        raise HTTPException(status_code=400, detail="Column name, table name, schema name, and domain cannot be empty")

    # Generate cache key
    cache_key = get_cache_key("col_desc", column_name, data_type, table_name, schema_name, domain)
    # Check cache for existing description
    if cache_key in DESCRIPTION_CACHE:
        # Log cache hit
        logger.info(f"Using cached column description for {schema_name}.{table_name}.{column_name}")
        # Return cached description
        return DESCRIPTION_CACHE[cache_key]

    try:
        # Get LLM client
        llm = get_llm_client()
        # Get domain context from config
        domain_context = CONFIG["domains"].get(domain, {}).get("context", "No domain context available")
        # Format prompt with table, column, and domain information
        prompt = CONFIG["prompts"]["column_description"].format(
            table_description=table_description,
            domain_context=domain_context,
            schema_name=schema_name,
            table_name=table_name,
            column_name=column_name,
            data_type=data_type,
            sample_values=",".join([str(value) for value in sample_data])
        )
        # Invoke LLM to generate description
        response = llm.invoke([HumanMessage(content=prompt)])
        # Clean the response
        description = response.content.strip()
        # Cache the description
        DESCRIPTION_CACHE[cache_key] = description
        # Log successful generation and caching
        logger.info(f"Column description generated and cached for {schema_name}.{table_name}.{column_name}")
        # Return the description
        return description
    # Handle any errors during generation
    except Exception as e:
        # Log error with stack trace
        logger.error(f"Error generating column description: {str(e)}\n"+ traceback.format_exc())
        # Raise HTTPException with error details
        raise HTTPException(status_code=500, detail=f"Error generating column description: {str(e)}")


# Function to validate and reformat a query
def validate_query(query: str) -> str:
    """
    Validate and reformat a query to ensure it is a valid SQL query with schema-qualified table names.

    Args:
        query (str): Input query or natural language question.

    Returns:
        str: Validated and reformatted SQL query.

    Raises:
        HTTPException: If query is empty, invalid, or LLM processing fails.
    """
    # Log the start of query validation
    logger.info("Validating and reformatting query")
    # Validate input
    if not query or not query.strip():
        # Log error for empty query
        logger.error("Query is empty")
        # Raise HTTPException for invalid input
        raise HTTPException(status_code=400, detail="Query cannot be empty")

    # Generate cache key
    cache_key = get_cache_key("validate_query", query)
    # Check cache for validated query
    if cache_key in QUERY_CACHE:
        # Log cache hit
        logger.info("Using cached query validation")
        # Return cached query
        return QUERY_CACHE[cache_key]

    try:
        # Get LLM client
        llm = get_llm_client()
        # Construct validation prompt
        validation_prompt = f"""
        Validate the following query or question: '{query}'
        - If it's a valid SQL query with schema-qualified table names (e.g., ecommerce.customers), return it unchanged.
        - If it's a natural language question or a SQL query without schema names, rephrase it into a valid SQL query using schema-qualified table names from the context below.
        - Select tables that contain the relevant columns (e.g., for 'payment_value' or 'payment_type', use ecommerce.order_payments).
        - Avoid using SELECT *; instead, specify relevant columns (e.g., order_id, payment_value).
        - If it's invalid or unsafe (e.g., DROP, DELETE), suggest a safe alternative or clarify the intent.
        - Use the following table context to select the correct tables:
        {TABLE_CONTEXT}
        Return a JSON object: {{"query": "..."}}.
        Ensure the output is strictly a JSON object, wrapped in ```json\n{{...}}\n```, with no additional text or explanations.
        """
        # Invoke LLM with validation prompt
        response = llm.invoke([HumanMessage(content=validation_prompt)])
        # Parse LLM response
        result = parse_llm_json_response(response.content.strip())
        # Check for query key in response
        if "query" not in result:
            # Log error for missing query key
            logger.error("LLM response missing 'query' key")
            # Raise HTTPException for invalid response
            raise HTTPException(status_code=500, detail="Invalid LLM response: missing 'query' key")

        # Extract validated query
        validated_query = result["query"]
        # Validate query content
        if not validated_query or not validated_query.strip():
            # Log error for empty or invalid query
            logger.error("LLM returned empty or invalid query")
            # Raise HTTPException for invalid query
            raise HTTPException(status_code=500, detail="LLM returned invalid query")

        # Cache the validated query
        QUERY_CACHE[cache_key] = validated_query
        # Log successful validation and caching
        logger.info("Query validation completed and cached")
        # Return validated query
        return validated_query
    # Handle any errors during validation
    except Exception as e:
        # Log error with stack trace
        logger.error(f"Error validating query: {str(e)}\n"+ traceback.format_exc())
        # Raise HTTPException with error details
        raise HTTPException(status_code=500, detail=f"Error validating query: {str(e)}")


# Function to extract schema-qualified table names from a SQL query
def extract_table_names(query: str) -> List[str]:
    """
    Extract schema-qualified table names from a SQL query using regex and LLM fallback.

    Args:
        query (str): SQL query to analyze.

    Returns:
        List[str]: List of schema-qualified table names (e.g., ['ecommerce.customers']).

    Raises:
        HTTPException: If table extraction fails.
    """
    # Log the start of table extraction
    logger.info("Extracting table names from query")
    # Validate input
    if not query or not query.strip():
        # Log error for empty query
        logger.error("Query is empty")
        # Return empty list for empty query
        return []

    try:
        # Define regex patterns for table extraction
        patterns = [
            r'FROM\s+([a-zA-Z_][a-zA-Z0-9_]*\.[a-zA-Z_][a-zA-Z0-9_]*)',
            r'JOIN\s+([a-zA-Z_][a-zA-Z0-9_]*\.[a-zA-Z_][a-zA-Z0-9_]*)',
            r'UPDATE\s+([a-zA-Z_][a-zA-Z0-9_]*\.[a-zA-Z_][a-zA-Z0-9_]*)',
            r'INSERT\s+INTO\s+([a-zA-Z_][a-zA-Z0-9_]*\.[a-zA-Z_][a-zA-Z0-9_]*)'
        ]
        # Initialize set for found tables
        found_tables = set()
        # Extract tables using regex patterns
        for pattern in patterns:
            matches = re.findall(pattern, query, re.IGNORECASE)
            found_tables.update(matches)

        # Return tables if found via regex
        if found_tables:
            # Log successful regex extraction
            logger.info(f"Table extraction successful via regex: {list(found_tables)}")
            # Return unique list of tables
            return list(found_tables)

        # Generate cache key for LLM fallback
        cache_key = get_cache_key("extract_tables", query)
        # Check cache for table extraction result
        if cache_key in QUERY_CACHE:
            # Log cache hit
            logger.info("Using cached table extraction result")
            # Return cached tables
            return QUERY_CACHE[cache_key]

        # Get LLM client for fallback extraction
        llm = get_llm_client()
        # Construct prompt for LLM table extraction
        prompt = f"""
        Analyze the query: '{query}'
        Extract all table names referenced, including schema names if present (e.g., ecommerce.customers).
        Use the following context to identify valid tables:
        {TABLE_CONTEXT}
        Return a JSON object: {{"tables": ["schema.table", ...]}}.
        Ensure the output is strictly a JSON object, wrapped in ```json\n{{...}}\n```, with no additional text or explanations.
        """
        # Invoke LLM with prompt
        response = llm.invoke([HumanMessage(content=prompt)])
        # Parse LLM response
        result = parse_llm_json_response(response.content.strip())
        # Extract tables from response
        tables = result.get("tables", [])
        # Cache the extracted tables
        QUERY_CACHE[cache_key] = tables
        # Log successful LLM extraction
        logger.info(f"LLM table extraction completed: {tables}")
        # Return extracted tables
        return tables
    # Handle any errors during extraction
    except Exception as e:
        # Log error with stack trace
        logger.error(f"Error extracting table names: {str(e)}\n"+ traceback.format_exc())
        # Return empty list on error
        return []


# Function to validate and rephrase a user question
def validate_user_question(question: str) -> Dict[str, str]:
    """
    Validate a user question for relevance to the e-commerce domain and rephrase if needed.

    Args:
        question (str): User-provided question or query.

    Returns:
        Dict[str, str]: JSON object with either 'rephrased_question' or 'error'.

    Raises:
        HTTPException: If validation fails or LLM processing errors occur.
    """
    # Log the start of question validation
    logger.info("Validating user question")
    # Validate input
    if not question or not question.strip():
        # Log error for empty question
        logger.error("Question is empty")
        # Raise HTTPException for invalid input
        raise HTTPException(status_code=400, detail="Question cannot be empty")

    # Generate cache key
    cache_key = get_cache_key("validate_question", question)
    # Check cache for validation result
    if cache_key in QUERY_CACHE:
        # Log cache hit
        logger.info("Using cached question validation result")
        # Return cached result
        return QUERY_CACHE[cache_key]

    try:
        # Get LLM client
        llm = get_llm_client()
        # Construct validation prompt
        validation_prompt = f"""
        You are validating questions for an e-commerce database query system. Analyze the following input: '{question}'

        Context about the database:
        {TABLE_CONTEXT}

        Validation rules:
        1. GREETINGS/OUT OF CONTEXT: If the input is:
           - Just a greeting (hello, hi, hey, good morning, etc.)
           - A simple acknowledgment (yes, no, ok, thanks, bye)
           - Completely unrelated to e-commerce (weather, jokes, general knowledge)
           - Too vague to form a database query
           Then return: {{"error": "The input appears to be a greeting or out of context for the e-commerce domain. Please provide a relevant question related to the database."}}

        2. VALID E-COMMERCE QUESTIONS include anything about:
           - Orders, products, customers, payments, reviews, sellers
           - Geographic data (cities, states, countries) in the context of orders/customers
           - Financial metrics (revenue, costs, prices, totals, freight)
           - Analytical queries (top N, trends, comparisons, counts, averages)
           - Time-based analysis (monthly, yearly, date ranges)
           - Category or status analysis

        3. If the question is valid but has minor issues:
           - Fix spelling and grammar errors
           - Clarify ambiguous phrasing
           - PRESERVE exact database terminology (don't change underscores, keep technical terms)
           - Examples: "health_beauty" stays "health_beauty", "order_id" stays "order_id"

        Examples of VALID questions (should be accepted):
        - "List top 5 cities by order value"
        - "Show me highest selling products"
        - "What's the average freight cost?"
        - "hi what are the top selling categories" (has greeting but also valid query)

        Examples of INVALID inputs (should be rejected):
        - "Hello"
        - "Thank you"
        - "What's the weather today?"
        - "Tell me a joke"
        - "Yes"

        Analyze the input and return ONLY a JSON object:
        - If valid: {{"rephrased_question": "..."}} (can be same as original if no rephrasing needed)
        - If invalid: {{"error": "The input appears to be a greeting or out of context for the e-commerce domain. Please provide a relevant question related to the database."}}

        Important: Even if the input starts with a greeting but contains a valid e-commerce question, treat it as VALID and just rephrase to remove the greeting.

        The output MUST be a valid JSON object wrapped in ```json\n{{...}}\n```
        """
        # Invoke LLM with validation prompt
        response = llm.invoke([HumanMessage(content=validation_prompt)])
        # Parse LLM response
        result = parse_llm_json_response(response.content.strip())
        # Cache the validation result
        QUERY_CACHE[cache_key] = result
        # Log successful validation and caching
        logger.info("Question validation completed and cached")
        # Return validation result
        return result
    # Handle any errors during validation
    except Exception as e:
        # Log error with stack trace
        logger.error(f"Error validating user question: {str(e)}\n"+ traceback.format_exc())
        # Raise HTTPException with error details
        raise HTTPException(status_code=500, detail=f"Error validating user question: {str(e)}")


# Function to extract table names from a natural language question
def extract_table_names_from_question(question: str) -> List[str]:
    """
    Extract schema-qualified table names from a natural language question.

    Args:
        question (str): User-provided question.

    Returns:
        List[str]: List of schema-qualified table names.

    Raises:
        HTTPException: If table extraction fails or invalid tables are referenced.
    """
    # Log the start of table extraction
    logger.info("Extracting table names from question")
    # Validate input
    if not question or not question.strip():
        # Log error for empty question
        logger.error("Question is empty")
        # Return empty list for empty question
        return []

    # Generate cache key
    cache_key = get_cache_key("extract_tables_question", question)
    # Check cache for extraction result
    if cache_key in QUERY_CACHE:
        # Log cache hit
        logger.info("Using cached table extraction from question")
        # Return cached tables
        return QUERY_CACHE[cache_key]

    try:
        # Get LLM client
        llm = get_llm_client()
        # Construct prompt for table extraction
        prompt = f"""
        You are a database assistant. Your task is to analyze the following user question and identify which tables from the provided table context are most relevant for answering the question.

        User Question:
        '{question}'

        STRICT SELECTION RULES:
        1. ONLY select tables that are listed in the TABLE CONTEXT below.
        2. DO NOT guess, invent, assume, or modify table names. Use only the tables that are exactly present in the table context.
        3. DO NOT include any table that is not listed, even if it seems related.
        4. If a concept in the question does not map to any table in the context, do NOT select any table for that concept.
        5. If no table is relevant or matches the user's question, return an empty list.
        6. Tables must be returned as fully schema-qualified names (e.g., ecommerce.customers).

        TABLE CONTEXT (choose only from these tables):
        {TABLE_CONTEXT}

        Output requirements:
        - Return a single JSON object with a key "tables" and a list of relevant schema-qualified table names as the value.
        - The output must be formatted as follows: ```json\n{{"tables": ["schema.table", ...]}}\n```
        - If no valid tables are found, return: ```json\n{{"tables": []}}\n```
        - Do NOT include any explanation, notes, or formatting outside the JSON code block.

        Your output should be only the JSON object, nothing else.
        """
        # Invoke LLM with prompt
        response = llm.invoke([HumanMessage(content=prompt)])
        # Parse LLM response
        result = parse_llm_json_response(response.content.strip())
        # Extract tables from response
        tables = result.get("tables", [])

        # Validate extracted tables against config
        valid_tables = sum([CONFIG["domains"][d]["tables"] for d in CONFIG["domains"]], [])
        invalid_tables = [t for t in tables if t not in valid_tables]
        if invalid_tables:
            # Log error for invalid tables
            logger.error(f"Invalid tables referenced: {invalid_tables}")
            # Raise HTTPException for invalid tables
            raise HTTPException(status_code=400, detail=f"Invalid tables referenced: {invalid_tables}")

        # Cache the extracted tables
        QUERY_CACHE[cache_key] = tables
        # Log successful extraction and caching
        logger.info(f"Extracted {len(tables)} tables from question: {tables}")
        # Return extracted tables
        return tables
    # Handle any errors during extraction
    except Exception as e:
        # Log error with stack trace
        logger.error(f"Error extracting table names from question: {str(e)}\n"+ traceback.format_exc())
        # Raise HTTPException with error details
        raise HTTPException(status_code=500, detail=f"Error extracting table names: {str(e)}")


# Function to retrieve schema information for tables
def retrieve_table_schemas(db_config: DBConfig, tables: List[str], domain: str) -> dict:
    """
    Retrieve schema information for a list of tables, generating descriptions if missing.

    Args:
        db_config (DBConfig): Database connection configuration.
        tables (List[str]): List of schema-qualified table names.
        domain (str): Domain context for description generation.

    Returns:
        dict: Schema information for the requested tables.

    Raises:
        HTTPException: If schema retrieval fails or invalid tables are provided.
    """
    # Log the start of schema retrieval
    logger.info(f"Retrieving table schemas for {len(tables)} tables in domain {domain}")
    # Check for empty table list
    if not tables:
        # Log warning for empty table list
        logger.warning("No tables provided for schema retrieval")
        # Return error response
        return {"error": "The query cannot be served as no tables could be identified from the question."}

    try:
        # Initialize list to store table information
        table_info = []
        # Process each table
        for table in tables:
            # Split table into schema and table name
            schema_name, table_name = table.split('.')
            # Validate table against config
            if not any(table in CONFIG["domains"][d]["tables"] for d in CONFIG["domains"]):
                # Log error for invalid table
                logger.error(f"Invalid table not found in config: {table}")
                # Raise HTTPException for invalid table
                raise HTTPException(status_code=400, detail=f"Invalid table: {table}")

            # Fetch table schema, description, and sample data
            schema, table_description, sample_data = fetch_table_schema(db_config, schema_name, table_name)
            # Generate table description if missing
            if not table_description:
                table_description = generate_table_description(table_name, schema_name, domain)

            # Generate column descriptions for missing ones
            for column in schema:
                if not column["description"]:
                    column["description"] = generate_column_description(
                        table_description, column["column_name"], column["data_type"],
                        table_name, schema_name, domain, column["sample_values"]
                    )

            # Append formatted table information
            table_info.append({
                "table_name": table,
                "table_description": table_description,
                "columns": [
                    {
                        "column_name": col["column_name"],
                        "data_type": col["data_type"],
                        "description": col["description"]
                    } for col in schema
                ]
            })

        # Log successful schema retrieval
        logger.info(f"Successfully retrieved schemas for {len(table_info)} tables")
        # Return schema information
        return {"tables": tables, "table_info": table_info}
    # Handle any errors during schema retrieval
    except Exception as e:
        # Log error with stack trace
        logger.error(f"Error retrieving table schemas: {str(e)}\n"+ traceback.format_exc())
        # Raise HTTPException with error details
        raise HTTPException(status_code=500, detail=f"Error retrieving table schemas: {str(e)}")


# Function to validate and fix SQL query syntax
def validate_and_fix_sql(query: str, schema_context: str, user_question: str = "") -> str:
    """
    Validate and fix SQL query syntax issues for PostgreSQL compatibility.

    Args:
        query (str): SQL query to validate and fix.
        schema_context (str): Schema context for validation.
        user_question (str, optional): User question for context. Defaults to "".

    Returns:
        str: Fixed SQL query.

    Raises:
        HTTPException: If validation fails or LLM processing errors occur.
    """
    # Log the start of SQL validation
    logger.info("Validating and fixing SQL query")
    # Validate input
    if not query or not query.strip():
        # Log error for empty query
        logger.error("Query is empty")
        # Return empty query
        return query

    try:
        # Get LLM client
        llm = get_llm_client()
        # Construct validation prompt
        validation_prompt = f"""
        # Prompt for PostgreSQL SQL Query Validation and Correction
        ## Role
        You are a PostgreSQL SQL expert with deep knowledge of PostgreSQL syntax, best practices, and query optimization.

        ## Tasks
        - Validate and correct a given PostgreSQL SQL query for syntax errors, aliasing issues, and adherence to PostgreSQL-specific best practices.
        - Ensure the corrected query preserves the original intent and logic.
        - Use the provided database schema to validate table and column references.
        - Output only the corrected SQL query without explanations or comments.

        ## Context
        - **Database Schema:**
          {schema_context}
          (The schema provides table names, column names, data types, and relationships for validation.)
        - **Query to Validate:**
          {query}
          (The user-provided SQL query to be corrected.)
        - **Validation Checklist:**
          1. **Reserved Keywords as Aliases**
             - Identify if aliases for tables or CTEs use PostgreSQL reserved keywords (e.g., `or`, `and`, `select`, `from`, `where`, `as`, `in`, `is`, `null`, `not`, `order`, `group`, `having`, `union`, `case`, `when`, `then`, `else`, `end`).
             - Correct by:
               - Renaming to meaningful, non-reserved aliases (e.g., `or` -> `ord`, `and` -> `a`, `order` -> `o`, `is` -> `i1`, `in` -> `i`).
               - Or wrapping in double quotes (e.g., `"or"`).
             - Prefer renaming over quoting for clarity unless explicitly required.
          2. **Alias Reference Validation**
             - Ensure every column reference uses the correct table or CTE alias (e.g., `c.column_name`, not `customers.column_name`).
             - Verify all aliases defined in `FROM`, `JOIN`, or `WITH` clauses are consistently used.
             - Validate CTE references by exact name match.
          3. **Column Existence**
             - Confirm every referenced column exists in the specified table or CTE per the schema.
             - Correct typos or non-existent columns (e.g., replace with correct column names or use placeholder `unknown_column` if unresolvable).
             - Use fully-qualified references (e.g., `alias.column_name` or `cte_name.column_name`).
          4. **Join Conditions**
             - Ensure every `JOIN` has a valid `ON` clause.
             - Verify join columns exist in their respective tables and use correct aliases.
          5. **CTE (WITH Clause) Validation**
             - Ensure CTE names are not reserved keywords (rename if necessary).
             - Confirm CTE column references match their definitions.
             - Validate all CTE references in the main query.
          6. **PostgreSQL-Specific Rules**
             - Use `DATE_TRUNC('unit', column)` for date truncation (e.g., `DATE_TRUNC('month', created_at)`). Avoid `DATEPART` or `DATETRUNC`.
             - Use `column::type` for casting (e.g., `amount::integer`). Avoid `CAST()`.
             - Use `||` for string concatenation. Avoid `+` or `CONCAT()`.
             - Use `LIMIT n` instead of `TOP n`.
             - Use `INTERVAL 'n unit'` for date arithmetic (e.g., `created_at + INTERVAL '1 month'`). Avoid `DATEADD`.
          7. **Ambiguous Column References**
             - Prefix all columns with table or CTE aliases in queries with multiple tables to avoid ambiguity.
             - In `GROUP BY`, use either fully-qualified `alias.column_name` or positional integers (e.g., `GROUP BY 1, 2`).

        ## Instructions
        - Correct all issues identified in the validation checklist.
        - Maintain the original query’s logic and structure unless corrections require restructuring (e.g., fixing invalid joins).
        - Ensure the query is valid and executable in PostgreSQL.
        - Use the provided schema to validate table names, column names, and relationships.
        - If a column or table is invalid and cannot be resolved from the schema, replace with a placeholder (e.g., `unknown_column`) and ensure the query remains syntactically valid.
        - Do not include explanations, comments, or reasoning in the output.

        ## Output
        - Strictly the corrected SQL query.
        - No additional text, comments, or explanations.
        """
        # Invoke LLM with validation prompt
        response = llm.invoke([HumanMessage(content=validation_prompt)])
        # Extract and clean the response
        fixed_query = response.content.strip()

        # Remove markdown code block markers if present
        if fixed_query.startswith("```sql"):
            fixed_query = fixed_query[6:]
        if fixed_query.startswith("```"):
            fixed_query = fixed_query[3:]
        if fixed_query.endswith("```"):
            fixed_query = fixed_query[:-3]

        # Clean and return fixed query
        fixed_query = fixed_query.strip()
        # Log successful validation and fixing
        logger.info("SQL query validated and fixed")
        # Return fixed query
        return fixed_query
    # Handle any errors during validation
    except Exception as e:
        # Log error with stack trace
        logger.error(f"Error validating SQL: {str(e)}\n"+ traceback.format_exc())
        # Return original query on error
        return query


# Function to decompose a complex question into sub-queries
def decompose_question(rephrased_question: str, tables: List[str], table_schemas: List[dict]) -> dict:
    """
    Decompose a complex question into sub-queries with schema grounding, returning structured JSON.

    Args:
        rephrased_question (str): Rephrased user question.
        tables (List[str]): List of schema-qualified table names.
        table_schemas (List[dict]): Schema information for the tables.

    Returns:
        dict: JSON object with decomposition results, including sub-questions, sub-queries, and final query.

    Raises:
        HTTPException: If decomposition fails or invalid queries are generated.
    """
    # Log the start of question decomposition
    logger.info("Decomposing question into sub-queries")
    # Validate inputs
    if not rephrased_question or not tables:
        # Log error for empty inputs
        logger.error("Question or tables list is empty")
        # Raise HTTPException for invalid input
        raise HTTPException(status_code=400, detail="Question and tables list cannot be empty")

    # Generate cache key
    cache_key = get_cache_key("decompose_question", rephrased_question, str(tables))
    # Check cache for decomposition result
    if cache_key in QUERY_CACHE:
        # Log cache hit
        logger.info("Using cached question decomposition")
        # Return cached result
        return QUERY_CACHE[cache_key]

    try:
        # Get LLM client
        llm = get_llm_client()
        # Format schema context for LLM
        schema_context_dict = [
            {
                "table_name": table_info["table_name"],
                "table_description": table_info["table_description"],
                "columns": [
                    {
                        "column_name": col["column_name"],
                        "data_type": col["data_type"],
                        "description": col["description"]
                    }
                    for col in table_info["columns"]
                ]
            }
            for table_info in table_schemas
        ]
        # Convert schema context to JSON
        schema_context = json.dumps(schema_context_dict, indent=2)
        # Create lightweight schema context for validation
        result = [
            {
                "table_name": table['table_name'],
                "columns": [col['column_name'] for col in table['columns']]
            }
            for table in schema_context_dict
        ]
        schema_context_lite = json.dumps(result, indent=2)

        # Construct decomposition prompt
        prompt = """
        # PostgreSQL Query Decomposition

        ## Role
        PostgreSQL SQL expert that analyzes user questions, determines if decomposition is needed, and generates executable SELECT queries using provided schemas.

        ## Tasks
        - Analyze user questions for complexity (simple vs complex)
        - Generate valid PostgreSQL SELECT queries using only specified tables/columns
        - For complex questions only: break into sub-questions with corresponding sub-queries
        - Return structured JSON responses

        ## Context
        **Input Variables:**
        - User's data question: {rephrased_question}
        - Available tables: {tables}
        - Database schema: {schema_context}

        **Question Types:**
        - **Simple**: Direct data requests that can be answered in one step (e.g., "Show all customers in New York")
        - **Complex**: Multi-step questions requiring logical breakdown (e.g., "Show top customers by revenue in each region with more than 10 orders")

        ## Instructions/Guidelines 

        ### PostgreSQL Syntax Rules
        ```sql
        -- Schema-qualified names
        ecommerce.orders

        -- Time grouping
        DATE_TRUNC('month', created_at)

        -- Type casting
        amount::integer

        -- Case-insensitive matching
        ILIKE '%pattern%'

        -- String concatenation
        first_name || ' ' || last_name

        -- String aggregation
        STRING_AGG(column, ', ')
        ```

        ### Schema Constraints
        - **CRITICAL**: Use ONLY tables/columns explicitly listed in the provided schema
        - **NEVER** assume or invent columns that don't exist
        - **VERIFY** every column reference against the schema before generating queries
        - For missing relationships: Return error instead of assuming connections

        **Before generating any query:**
        1. List all required columns for the question
        2. Verify each column exists in the provided schema
        3. If ANY required column is missing, return missing data response
        4. Only proceed if ALL columns are confirmed to exist

        **Example of Missing Data Response:**
        Question: "Find top performing items by category"
        Required: performance_metric in items table, category_id in items table
        Schema Check: performance_metric NOT found in schema.items
        Response: Return missing_elements error, NOT a query with invented columns

        ### Query Construction

        **When NOT to Decompose (Simple):**
        - Single table queries with basic filtering/sorting
        - Straightforward joins between 2-3 tables
        - Basic aggregations (SUM, COUNT, AVG) on one dataset
        - Direct data retrieval without complex logic

        **When to Decompose (Complex):**
        - Multi-step calculations requiring intermediate results
        - Questions needing multiple aggregations across different groupings
        - Filtering that depends on results from other queries
        - Top-N queries within categories
        - Questions with "and then" or "for each" logic

        **Process:**
        1. **Analyze** question for above criteria
        2. **Simple**: Write direct SELECT query
        3. **Complex**: Break into logical sub-questions → create sub-queries → combine with CTEs
        4. **Validate** all references against schema

        ## Output

        ### Simple Questions
        ```json
        {{
          "decomposition_needed": false,
          "final_query": "SELECT column1, column2 FROM schema.table WHERE condition;"
        }}
        ```

        ### Simple Questions with Missing Data
        ```json
        {{
          "decomposition_needed": false,
          "error": "Required data not available in schema",
          "missing_elements": ["table_name.column_name"],
          "final_query": null
        }}
        ```

        ### Complex Questions
        ```json
        {{
          "decomposition_needed": true,
          "sub_questions": ["Sub-question 1", "Sub-question 2"],
          "sub_queries": ["SELECT ...", "SELECT ..."],
          "final_query": "WITH cte1 AS (...), cte2 AS (...) SELECT ... FROM cte1 JOIN cte2 ..."
        }}
        ```

        ### Complex Questions with Missing Data
        ```json
        {{
          "decomposition_needed": true,
          "sub_questions": ["Sub-question 1", "Sub-question 2 (data not available)"],
          "sub_queries": ["SELECT ...", null],
          "missing_elements": ["table_name.column_name"],
          "final_query": null,
          "error": "Cannot complete query due to missing schema elements"
        }}
        ```

        ### Requirements
        - All queries must be valid PostgreSQL SELECT statements
        - Use schema-qualified table names
        - Return only JSON, no explanations
        - Handle missing schema data gracefully
        - If the question asks for “quantity” or any other column that is NOT in the schema, you must stop and return the JSON error, even if you expect that column to exist.
        - NEVER use columns that do not appear in the explicit schema.
        """.format(
            rephrased_question=rephrased_question,
            tables=", ".join(tables),
            schema_context=schema_context
        )
        # Invoke LLM with decomposition prompt
        response = llm.invoke([HumanMessage(content=prompt)])
        # Parse LLM response
        result = parse_llm_json_response(response.content.strip())
        # Check if decomposition is needed
        decomposition_needed = result.get("decomposition_needed", False)

        # Process queries based on decomposition needs
        if decomposition_needed:
            sub_questions = result.get("sub_questions", [])
            sub_queries = result.get("sub_queries", [])
            final_query = result.get("final_query", "")
            # Validate and fix sub-queries
            fixed_sub_queries = [validate_and_fix_sql(q, schema_context_lite, sub_questions[i])
                                for i, q in enumerate(sub_queries) if q]
            # Validate and fix final query
            final_query = validate_and_fix_sql(final_query, schema_context_lite,
                                              rephrased_question) if final_query else ""
            sub_queries = fixed_sub_queries
            # Combine all queries for validation
            all_queries = sub_queries + ([final_query] if final_query else [])
        else:
            sub_questions = []
            sub_queries = []
            final_query = result.get("final_query", "")
            # Validate and fix final query
            final_query = validate_and_fix_sql(final_query, schema_context_lite,
                                              rephrased_question) if final_query else ""
            all_queries = [final_query] if final_query else []

        # Validate queries for dangerous operations and table validity
        valid_tables = sum([CONFIG["domains"][d]["tables"] for d in CONFIG["domains"]], [])
        dangerous_keywords = ["DROP", "DELETE", "INSERT", "UPDATE", "CREATE", "ALTER", "TRUNCATE", "EXEC", "EXECUTE"]
        for idx, query in enumerate(all_queries):
            if not query:
                continue
            query_upper = query.strip().upper()
            # Check for dangerous operations
            for keyword in dangerous_keywords:
                if re.search(rf'\b{keyword}\b', query_upper):
                    if keyword in ["DROP", "DELETE", "UPDATE", "CREATE", "ALTER", "TRUNCATE"] and \
                            re.search(rf'\b{keyword}\s+(TABLE|DATABASE|SCHEMA|INDEX|VIEW)\b', query_upper):
                        # Log error for dangerous operation
                        logger.error(f"Dangerous operation '{keyword}' found in query {idx}")
                        # Raise HTTPException for forbidden operation
                        raise HTTPException(status_code=400,
                                            detail=f"Query {idx} contains forbidden operation: {keyword}")

            # Validate table names in query
            query_tables = extract_table_names(query)
            invalid_tables = [t for t in query_tables if t not in valid_tables]
            if invalid_tables:
                # Log error for invalid tables
                logger.error(f"Invalid tables in query {idx}: {invalid_tables}")
                # Raise HTTPException for invalid tables
                raise HTTPException(status_code=400, detail=f"Invalid tables in query {idx}: {invalid_tables}")

        # Format decomposition result
        formatted_result = {
            "sub_questions": sub_questions,
            "sub_queries": sub_queries,
            "final_query": final_query,
            "decomposition_needed": decomposition_needed
        }
        # Cache the decomposition result
        QUERY_CACHE[cache_key] = formatted_result
        # Log successful decomposition and caching
        logger.info("Question decomposition completed and cached")
        # Return decomposition result
        return formatted_result
    # Handle HTTP exceptions
    except HTTPException:
        raise
    # Handle any other errors
    except Exception as e:
        # Log error with stack trace
        logger.error(f"Error decomposing question: {str(e)}\n"+ traceback.format_exc())
        # Raise HTTPException with error details
        raise HTTPException(status_code=500, detail=f"Error decomposing question: {str(e)}")


# API endpoint to extract schema information
@app.post("/schema/extract", response_model=List[TableSchema])
async def extract_schema(db_config: DBConfig, domain: str, table: Optional[str] = None):
    """
    Extract schema information for one or all tables in a domain.

    Args:
        db_config (DBConfig): Database connection configuration.
        domain (str): Domain context (e.g., 'ecommerce').
        table (Optional[str]): Specific schema-qualified table name, if provided.

    Returns:
        List[TableSchema]: List of table schemas with descriptions.

    Raises:
        HTTPException: If domain or table is invalid or schema retrieval fails.
    """
    # Log the start of schema extraction
    logger.info(f"Extract schema endpoint called - domain: {domain}, table: {table}")
    # Validate domain
    if domain not in CONFIG["domains"]:
        # Log error for invalid domain
        logger.error(f"Invalid domain requested: {domain}")
        # Raise HTTPException for invalid domain
        raise HTTPException(status_code=400, detail=f"Invalid domain: {domain}")

    # Determine table list to process
    table_list = [table] if table else CONFIG["domains"][domain]["tables"]
    # Log number of tables to process
    logger.info(f"Processing {len(table_list)} tables")

    # Validate specific table if provided
    if table and table not in CONFIG["domains"][domain]["tables"]:
        # Log error for invalid table
        logger.error(f"Invalid table requested: {table}")
        # Raise HTTPException for invalid table
        raise HTTPException(status_code=400, detail=f"Invalid table: {table}")

    # Initialize list for output schemas
    output_schemas = []
    # Process each table
    for i, table in enumerate(table_list):
        # Log table processing
        logger.info(f"Processing table {i + 1}/{len(table_list)}: {table}")
        # Split table into schema and table name
        schema_name, table_name = table.split('.')
        # Fetch schema, description, and sample data
        schema, table_description, sample_data_dict = fetch_table_schema(db_config, schema_name, table_name)

        # Generate table description if missing
        if not table_description:
            # Log description generation
            logger.info(f"Generating table description for {table_name}")
            table_description = generate_table_description(table_name, schema_name, domain)

        # Generate descriptions for columns without them
        columns_needing_descriptions = [col for col in schema if not col["description"]]
        # Log number of columns needing descriptions
        logger.info(f"Generating descriptions for {len(columns_needing_descriptions)} columns")
        for column in columns_needing_descriptions:
            column["description"] = generate_column_description(
                table_description, column["column_name"], column["data_type"], table_name, schema_name, domain,
                column["sample_values"]
            )

        # Format output schema
        output_schema = {
            "table_name": f"{schema_name}.{table_name}",
            "table_description": table_description,
            "columns": [ColumnSchema(**col) for col in schema]
        }
        # Append to output schemas
        output_schemas.append(output_schema)
        # Log completion of table processing
        logger.debug(f"Completed processing table {table}")

    # Log successful endpoint completion
    logger.info(f"Extract schema endpoint completed - returned {len(output_schemas)} schemas")
    # Return output schemas
    return output_schemas


# API endpoint to generate a table description
@app.post("/description/generate", response_model=dict)
async def generate_description(request: GenerateDescriptionRequest):
    """
    Generate a description for a specified table.

    Args:
        request (GenerateDescriptionRequest): Request containing schema_name, table_name, and domain.

    Returns:
        dict: Dictionary with table name and generated description.

    Raises:
        HTTPException: If domain or table is invalid.
    """
    # Log the start of description generation
    logger.info(
        f"Generate description endpoint called for {request.schema_name}.{request.table_name} in domain {request.domain}")
    # Validate domain
    if request.domain not in CONFIG["domains"]:
        # Log error for invalid domain
        logger.error(f"Invalid domain in generate description: {request.domain}")
        # Raise HTTPException for invalid domain
        raise HTTPException(status_code=400, detail=f"Invalid domain: {request.domain}")
    # Validate table
    if f"{request.schema_name}.{request.table_name}" not in CONFIG["domains"][request.domain]["tables"]:
        # Log error for invalid table
        logger.error(f"Invalid table in generate description: {request.schema_name}.{request.table_name}")
        # Raise HTTPException for invalid table
        raise HTTPException(status_code=400, detail=f"Invalid table: {request.schema_name}.{request.table_name}")

    # Generate table description
    description = generate_table_description(request.table_name, request.schema_name, request.domain)
    # Format result
    result = {"table_name": f"{request.schema_name}.{request.table_name}", "description": description}
    # Log successful endpoint completion
    logger.info("Generate description endpoint completed successfully")
    # Return result
    return result


# API endpoint to generate full schema with descriptions
@app.post("/description/generate_full", response_model=TableSchema)
async def generate_full_description(db_config: DBConfig, request: GenerateDescriptionRequest):
    """
    Generate full schema with descriptions for a specified table.

    Args:
        db_config (DBConfig): Database connection configuration.
        request (GenerateDescriptionRequest): Request containing schema_name, table_name, and domain.

    Returns:
        TableSchema: Full table schema with descriptions.

    Raises:
        HTTPException: If domain or table is invalid or schema retrieval fails.
    """
    # Log the start of full description generation
    logger.info(
        f"Generate full description endpoint called for {request.schema_name}.{request.table_name} in domain {request.domain}")
    # Validate domain
    if request.domain not in CONFIG["domains"]:
        # Log error for invalid domain
        logger.error(f"Invalid domain in generate full description: {request.domain}")
        # Raise HTTPException for invalid domain
        raise HTTPException(status_code=400, detail=f"Invalid domain: {request.domain}")
    # Validate table
    if f"{request.schema_name}.{request.table_name}" not in CONFIG["domains"][request.domain]["tables"]:
        # Log error for invalid table
        logger.error(f"Invalid table in generate full description: {request.schema_name}.{request.table_name}")
        # Raise HTTPException for invalid table
        raise HTTPException(status_code=400, detail=f"Invalid table: {request.schema_name}.{request.table_name}")

    # Fetch schema, description, and sample data
    schema, table_description, sample_data_dict = fetch_table_schema(db_config, request.schema_name, request.table_name)

    # Generate table description if missing
    if not table_description:
        # Log description generation
        logger.info("Generating missing table description")
        table_description = generate_table_description(request.table_name, request.schema_name, request.domain)

    # Generate descriptions for columns without them
    columns_needing_desc = [col for col in schema if not col["description"]]
    # Log number of columns needing descriptions
    logger.info(f"Generating descriptions for {len(columns_needing_desc)} columns")
    for column in schema:
        if not column["description"]:
            column["description"] = generate_column_description(
                table_description, column["column_name"], column["data_type"], request.table_name, request.schema_name,
                request.domain, column["sample_values"]
            )

    # Format result
    result = {
        "table_name": f"{request.schema_name}.{request.table_name}",
        "table_description": table_description,
        "columns": [ColumnSchema(**col) for col in schema]
    }
    # Log successful endpoint completion
    logger.info("Generate full description endpoint completed successfully")
    # Return result
    return result


# API endpoint to update table and column descriptions
@app.post("/description/update", response_model=dict)
async def update_description(db_config: DBConfig, request: UpdateDescriptionRequest):
    """
    Update table and column descriptions in the database.

    Args:
        db_config (DBConfig): Database connection configuration.
        request (UpdateDescriptionRequest): Request containing schema_name, table_name, and descriptions.

    Returns:
        dict: Status of the update operation.

    Raises:
        HTTPException: If table is invalid or update fails.
    """
    # Log the start of description update
    logger.info(f"Update description endpoint called for {request.schema_name}.{request.table_name}")
    # Validate table against config
    if f"{request.schema_name}.{request.table_name}" not in sum(
            [CONFIG["domains"][d]["tables"] for d in CONFIG["domains"]], []):
        # Log error for invalid table
        logger.error(f"Invalid table in update description: {request.schema_name}.{request.table_name}")
        # Raise HTTPException for invalid table
        raise HTTPException(status_code=400, detail=f"Invalid table: {request.schema_name}.{request.table_name}")

    # Update descriptions in the database
    result = update_descriptions(
        db_config, request.schema_name, request.table_name,
        request.table_description, request.column_descriptions
    )
    # Log successful endpoint completion
    logger.info("Update description endpoint completed successfully")
    # Return update result
    return result


# API endpoint to process a user query
@app.post("/query/process_user_query", response_model=dict)
async def process_user_query(db_config: DBConfig, request: QueryRequest):
    """
    Process a user query by validating, extracting tables, determining domain,
    retrieving schemas, and decomposing the question into executable queries.

    Args:
        db_config (DBConfig): Database configuration object
        request (QueryRequest): Query request containing the user query and domain

    Returns:
        dict: Response containing rephrased question, tables, schemas, sub-queries,
              final query, and processing time

    Raises:
        HTTPException: If an error occurs during query processing
    """
    # Log the start of user query processing
    logger.info(f"Process user query endpoint called with query: {request.query}")
    # Log request details
    logger.debug(f"Request domain: {request.domain}, execute: {request.execute}")
    try:
        # Record start time for performance tracking
        start_time = time.time()
        # Log query processing start
        logger.info("Starting user query processing")

        # Step 1: Validate user question
        logger.info("Step 1: Validating user question")
        validation_result = validate_user_question(request.query)
        if "error" in validation_result:
            # Log validation failure
            logger.warning(f"User question validation failed: {validation_result['error']}")
            # Return error response
            return {"error": validation_result["error"]}

        # Extract rephrased question
        rephrased_question = validation_result["rephrased_question"]
        # Log successful validation
        logger.info(f"Question validated and rephrased: {rephrased_question}")
        # Log validation duration
        logger.info(f"Validation took {time.time() - start_time:.2f}s")

        # Step 2: Extract table names
        step2_start = time.time()
        logger.info("Step 2: Extracting table names from question")
        tables = extract_table_names_from_question(rephrased_question)
        # Log extracted tables
        logger.info(f"Extracted {len(tables)} tables: {tables}")
        # Log table extraction duration
        logger.info(f"Table extraction took {time.time() - step2_start:.2f}s")

        # Step 3: Determine domain
        logger.info("Step 3: Determining domain")
        domain = request.domain
        if not domain:
            # Log auto-detection of domain
            logger.debug("No domain specified, auto-detecting from tables")
            for d in CONFIG["domains"]:
                if any(t in CONFIG["domains"][d]["tables"] for t in tables):
                    domain = d
                    # Log auto-detected domain
                    logger.info(f"Auto-detected domain: {domain}")
                    break
            if not domain:
                # Default to first domain if none detected
                domain = list(CONFIG["domains"].keys())[0]
                # Log default domain
                logger.info(f"Defaulting to first domain: {domain}")
        else:
            # Log specified domain
            logger.info(f"Using specified domain: {domain}")

        # Step 4: Retrieve table schemas
        step4_start = time.time()
        logger.info("Step 4: Retrieving table schemas")
        schema_result = retrieve_table_schemas(db_config, tables, domain)
        if "error" in schema_result:
            # Log schema retrieval failure
            logger.warning(f"Schema retrieval failed: {schema_result['error']}")
            # Return error response
            return schema_result
        # Log schema retrieval duration
        logger.info(f"Schema retrieval took {time.time() - step4_start:.2f}s")

        # Extract table information
        table_info = schema_result["table_info"]
        # Log schema retrieval details
        logger.debug(f"Retrieved schema info for {len(table_info)} tables")

        # Step 5: Decompose question into queries
        step5_start = time.time()
        logger.info("Step 5: Decomposing question into queries")
        decomposition_result = decompose_question(rephrased_question, tables, table_info)
        if "error" in decomposition_result:
            # Log decomposition failure
            logger.warning(f"Question decomposition failed: {decomposition_result['error']}")
            # Return error response
            return decomposition_result
        # Log decomposition duration
        logger.info(f"Question decomposition took {time.time() - step5_start:.2f}s")

        # Calculate total processing time
        total_time = time.time() - start_time
        # Format response
        response = {
            "rephrased_question": rephrased_question,
            "tables": tables,
            "table_info": table_info,
            "sub_questions": decomposition_result["sub_questions"],
            "sub_queries": decomposition_result["sub_queries"],
            "final_query": decomposition_result["final_query"],
            "processing_time": total_time
        }

        # Log successful completion and response
        logger.info(f"Process user query completed successfully in {total_time:.2f}s")
        logger.info(f"Response from process_user_query: {response}")
        # Return response
        return response

    # Handle any errors during processing
    except Exception as e:
        # Log error with stack trace
        logger.error(f"Error in process_user_query: {str(e)}\n"+ traceback.format_exc(), exc_info=True)
        # Raise HTTPException with error details
        raise HTTPException(status_code=500, detail=f"Error processing user query: {str(e)}")


# API endpoint to execute a SQL query
@app.post("/query/execute", response_model=dict)
async def execute_query_endpoint(request: ExecuteQueryRequest):
    """
    Execute a provided SQL query against the database.

    Args:
        request (ExecuteQueryRequest): Request containing the query and database config

    Returns:
        dict: Query execution results

    Raises:
        HTTPException: If an error occurs during query execution
    """
    # Log the start of query execution
    logger.info("Execute query endpoint called")
    # Log query details
    logger.debug(f"Query to execute: {request.query}")
    # Note: Consider replacing print with logger for consistency
    print(request)
    # Extract table names from query
    tables = extract_table_names(request.query)
    # Log extracted tables
    logger.info(f"Extracted {len(tables)} tables for execution: {tables}")
    # Execute query
    result = execute_query(request.db_config, request.query, tables)
    # Log successful execution
    logger.info("Query execution completed successfully")
    # Return execution result
    return result


# API endpoint to summarize query results
@app.post("/query/summarize", response_model=dict)
async def summarize_query(request: SummarizeQueryRequest):
    """
    Summarize query results or generate a summary based on a prompt.

    Args:
        request (SummarizeQueryRequest): Request containing results, prompt, and questions

    Returns:
        dict: Summary of the query results or prompt

    Raises:
        HTTPException: If neither results nor prompt are provided, or if summarization fails
    """
    # Log the start of summarization
    logger.info("Summarize query endpoint called")
    try:
        # Check if results or prompt is provided
        if request.results is not None:
            # Log summarization of results
            logger.info(f"Summarizing {len(request.results)} results")
            # Summarize results
            summary = summarize_results(
                request.results,
                prompt=request.prompt,
                user_question=request.user_question,
                rephrased_question=request.rephrased_question
            )
        elif request.prompt is not None:
            # Log summarization with custom prompt
            logger.info("Summarizing with custom prompt")
            # Summarize with prompt
            summary = summarize_results(
                [],
                prompt=request.prompt,
                user_question=request.user_question,
                rephrased_question=request.rephrased_question
            )
        else:
            # Log error for missing input
            logger.error("Neither results nor prompt provided for summarization")
            # Raise HTTPException for invalid input
            raise HTTPException(status_code=422, detail="Either 'results' or 'prompt' must be provided")

        # Log successful summarization
        logger.info("Summarization completed successfully")
        # Return summary
        return {"summary": summary}
    # Handle any errors during summarization
    except Exception as e:
        # Log error with stack trace
        logger.error(f"Error summarizing query results: {str(e)}\n"+ traceback.format_exc())
        # Raise HTTPException with error details
        raise HTTPException(status_code=500, detail=f"Error summarizing query results: {str(e)}")


# API endpoint to retrieve audit logs
@app.post("/audit/logs", response_model=dict)
async def get_audit_logs(db_config: DBConfig, limit: int = 100, offset: int = 0):
    """
    Retrieve audit logs from the database with pagination.

    Args:
        db_config (DBConfig): Database configuration object
        limit (int): Maximum number of logs to return (default: 100)
        offset (int): Offset for pagination (default: 0)

    Returns:
        dict: Audit logs and total count
    """
    # Log the start of audit log retrieval
    logger.info(f"Get audit logs endpoint called with limit={limit}, offset={offset}")
    # Fetch audit logs
    result = fetch_audit_logs(db_config, limit, offset)
    # Log successful retrieval
    logger.info(f"Audit logs retrieved successfully - {len(result['logs'])} logs, total: {result['total_count']}")
    # Return audit logs
    return result


# API endpoint to clear all caches
@app.post("/cache/clear")
async def clear_cache():
    """
    Clear all caches (description, query, schema, and LLM client).

    Returns:
        dict: Status and message confirming cache clearance
    """
    # Log the start of cache clearing
    logger.info("Clear cache endpoint called")
    # Store cache sizes for logging
    global DESCRIPTION_CACHE, QUERY_CACHE
    desc_cache_size = len(DESCRIPTION_CACHE)
    query_cache_size = len(QUERY_CACHE)

    # Clear global caches
    DESCRIPTION_CACHE.clear()
    QUERY_CACHE.clear()
    # Clear cached function results
    fetch_table_schema_cached.cache_clear()
    get_llm_client.cache_clear()

    # Log successful cache clearing
    logger.info(f"All caches cleared - description: {desc_cache_size}, query: {query_cache_size}")
    # Return success response
    return {"status": "success", "message": "All caches cleared"}


# API endpoint to retrieve cache statistics
@app.get("/cache/stats")
async def get_cache_stats():
    """
    Retrieve statistics about current cache usage.

    Returns:
        dict: Cache statistics including sizes and cache info
    """
    # Log the start of cache stats retrieval
    logger.info("Cache stats endpoint called")
    # Gather cache statistics
    stats = {
        "description_cache_size": len(DESCRIPTION_CACHE),
        "query_cache_size": len(QUERY_CACHE),
        "schema_cache_info": fetch_table_schema_cached.cache_info(),
        "llm_client_cache_info": get_llm_client.cache_info()
    }
    # Log retrieved stats
    logger.info(f"Cache stats retrieved: {stats}")
    # Return cache stats
    return stats


# API endpoint for health check
@app.get("/health")
async def health_check():
    """
    Perform a health check on the application, verifying API key and configuration.

    Returns:
        dict: Health status and cache statistics, or error details if unhealthy
    """
    # Log the start of health check
    logger.info("Health check endpoint called")
    try:
        # Check OpenAI API key
        if not os.getenv("OPENAI_API_KEY"):
            # Log error for missing API key
            logger.error("Health check failed - OPENAI_API_KEY not set")
            # Return unhealthy status
            return {"status": "unhealthy", "error": "OPENAI_API_KEY not set"}

        # Verify configuration
        if not CONFIG or not TABLE_CONTEXT:
            # Log error for missing configuration
            logger.error("Health check failed - Configuration not loaded properly")
            # Return unhealthy status
            return {"status": "unhealthy", "error": "Configuration not loaded properly"}

        # Gather cache statistics
        cache_stats = {
            "description_cache_size": len(DESCRIPTION_CACHE),
            "query_cache_size": len(QUERY_CACHE)
        }

        # Log successful health check
        logger.info(f"Health check passed - cache stats: {cache_stats}")
        # Return healthy status with cache stats
        return {
            "status": "healthy",
            "cache_stats": cache_stats
        }
    # Handle any errors during health check
    except Exception as e:
        # Log error with stack trace
        logger.error(f"Health check failed with exception: {str(e)}\n"+ traceback.format_exc())
        # Return unhealthy status with error details
        return {"status": "unhealthy", "error": str(e)}


# Main entry point to run the FastAPI application
if __name__ == "__main__":
    # Log application startup
    logger.info("Starting FastAPI application")
    # Run FastAPI using Uvicorn server
    uvicorn.run(app, host="0.0.0.0", port=8002)