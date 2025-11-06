# Database Schema Management API - Usage Documentation

## About This API

This is a **FastAPI-based** Database Schema Management API that provides intelligent database schema analysis, natural language query processing, and AI-powered documentation generation.

### FastAPI Framework

This API is built using [FastAPI](https://fastapi.tiangolo.com/), a modern, fast (high-performance) web framework for building APIs with Python 3.7+ based on standard Python type hints.

#### Key FastAPI Features Used:

- **High Performance**: One of the fastest Python frameworks available, comparable to NodeJS and Go
- **Automatic Documentation**: Interactive API docs automatically generated at `/docs` (Swagger UI) and `/redoc` (ReDoc)
- **Type Safety**: Full Python type hints for request/response validation and IDE support
- **Pydantic Models**: Automatic request/response validation using Pydantic data models
- **Async Support**: Built-in support for asynchronous operations (though this API uses sync operations)
- **Security**: Built-in security features and dependency injection system
- **Standards-Based**: Based on OpenAPI (formerly Swagger) and JSON Schema standards

#### Synchronous vs Asynchronous Operations

FastAPI supports both synchronous and asynchronous operations, giving developers flexibility in how they handle requests.

##### Asynchronous (Async) Operations

**What it is**: Non-blocking operations that allow the server to handle other requests while waiting for I/O operations (database queries, API calls, file operations).

**Benefits**:
- Higher concurrency and throughput
- Better resource utilization
- Ideal for I/O-bound operations
- Can handle thousands of concurrent connections

**Example of Async Endpoint**:
```python
@app.get("/async-example")
async def async_endpoint():
    # Non-blocking database query
    result = await database.fetch_data()
    # Non-blocking API call
    external_data = await httpx.get("https://api.example.com/data")
    return {"result": result, "external": external_data}
```

**When to use Async**:
- Database operations with many concurrent requests
- External API calls
- File I/O operations
- WebSocket connections
- High-traffic applications

##### Synchronous (Sync) Operations

**What it is**: Blocking operations where the server waits for each operation to complete before moving to the next.

**Benefits**:
- Simpler code structure
- Easier debugging and testing
- Better for CPU-intensive tasks
- No need to manage async/await complexity

**Example of Sync Endpoint**:
```python
@app.get("/sync-example")
def sync_endpoint():
    # Blocking database query
    result = database.fetch_data()
    # Blocking computation
    processed_data = heavy_computation(result)
    return {"result": processed_data}
```

**When to use Sync**:
- CPU-intensive operations
- Simple applications with low concurrency
- When external dependencies don't support async
- Legacy code integration

##### Why This API Uses Sync Operations

This Database Schema Management API primarily uses **synchronous operations** for several reasons:

1. **AI Processing**: OpenAI API calls and LLM operations are CPU and network intensive
2. **Database Operations**: PostgreSQL operations via psycopg2 (which is synchronous)
3. **Complex Processing**: Multi-step operations that are easier to manage synchronously
4. **Simplicity**: Cleaner code for complex business logic without async complexity
5. **Performance Trade-offs**: The bottleneck is AI processing time, not concurrency

**Example from this API**:
```python
@app.post("/query/process_user_query")
async def process_user_query(db_config: DBConfig, request: QueryRequest):
    # Even though the function is marked async, most operations are sync
    validation_result = validate_user_question(request.query)  # Sync
    tables = extract_table_names_from_question(rephrased_question)  # Sync
    schema_result = retrieve_table_schemas(db_config, tables, domain)  # Sync
    return response
```

**Note**: Some endpoints are marked `async` for FastAPI compatibility and potential future async operations, but the underlying operations remain synchronous.

##### Performance Considerations

**Async Advantages**:
- Can handle 1000+ concurrent requests
- Better for I/O-bound workloads
- Lower memory usage per connection

**Sync Advantages**:
- Simpler error handling
- Easier to debug and maintain
- Better for CPU-intensive tasks
- No async/await learning curve

For this API, the choice of sync operations is appropriate because the primary bottlenecks are:
- AI model inference time (CPU/GPU intensive)
- Complex data processing
- Database schema analysis

Rather than request concurrency, which async would optimize for.

#### Accessing Interactive Documentation

Once the API is running, you can access:

- **Swagger UI**: `http://localhost:8002/docs` - Interactive API documentation with test interface
- **ReDoc**: `http://localhost:8002/redoc` - Alternative documentation interface
- **OpenAPI Schema**: `http://localhost:8002/openapi.json` - Raw OpenAPI specification

### API Architecture

This FastAPI application integrates several advanced technologies:

- **AI Integration**: OpenAI GPT-4 for natural language processing and description generation
- **Database**: PostgreSQL with psycopg2 for database operations
- **AWS Services**: S3 for configuration storage, Secrets Manager for credentials
- **Caching**: LRU cache and in-memory caching for performance optimization
- **Logging**: Comprehensive logging with configurable levels
- **CORS**: Cross-Origin Resource Sharing support for web applications

---

This document provides comprehensive usage examples for all endpoints in the Database Schema Management API.

## HTTP Methods Overview

Understanding when to use different HTTP methods:

### GET - Retrieve Data
- **Purpose**: Fetch data without modifying server state
- **Characteristics**: 
  - Safe and idempotent (can be called multiple times safely)
  - Parameters passed in URL query string
  - No request body
  - Cacheable by browsers and proxies
- **When to use**: Reading data, health checks, getting statistics

### POST - Create or Process Data
- **Purpose**: Submit data for processing, create new resources, or perform operations
- **Characteristics**:
  - Not idempotent (multiple calls may have different effects)
  - Data sent in request body
  - Can modify server state
  - Not cached by default
- **When to use**: Creating records, processing queries, updating data, complex operations requiring request body

### PUT - Update/Replace Data
- **Purpose**: Update or replace existing resources
- **Characteristics**:
  - Idempotent (same result when called multiple times)
  - Typically replaces entire resource
- **When to use**: Full updates of existing resources

### PATCH - Partial Update
- **Purpose**: Partially update existing resources
- **When to use**: Updating specific fields without replacing entire resource

### DELETE - Remove Data
- **Purpose**: Remove resources from server
- **When to use**: Deleting records or resources

## API Method Usage in This Application

| Method | Endpoints | Reasoning |
|--------|-----------|-----------|
| **GET** | `/health`, `/cache/stats` | Read-only operations that don't modify state |
| **POST** | All other endpoints | Operations that process data, modify state, or require complex request bodies |

## Base Configuration

All endpoints (except health check and cache operations) require a `DBConfig` object:

```json
{
  "dbname": "olist_ecommerce",
  "user": "your_username", 
  "password": "your_password",
  "host": "your_host",
  "port": 5432
}
```

## API Endpoints

### 1. Health Check

**Endpoint:** `GET /health`  
**Method:** GET  
**Why GET?** This is a read-only operation that checks system status without modifying any data. GET is perfect for health checks as they're safe, idempotent, and can be cached.

**Description:** Check the health status of the API and verify configuration.

**Sample Request:**
```bash
curl -X GET "http://localhost:8002/health"
```

**Sample Response:**
```json
{
  "status": "healthy",
  "cache_stats": {
    "description_cache_size": 15,
    "query_cache_size": 8
  }
}
```

**Error Response:**
```json
{
  "status": "unhealthy",
  "error": "OPENAI_API_KEY not set"
}
```

---

### 2. Extract Schema Information

**Endpoint:** `POST /schema/extract`  
**Method:** POST  
**Why POST?** This endpoint requires database credentials in the request body, and the operation involves processing and potentially generating descriptions (modifying cache state). POST is appropriate for operations that send sensitive data and modify server state.

**Description:** Extract schema information for one or all tables in a domain.

**Sample Request (All tables in domain):**
```bash
curl -X POST "http://localhost:8002/schema/extract?domain=ecommerce" \
  -H "Content-Type: application/json" \
  -d '{
    "dbname": "olist_ecommerce",
    "user": "postgres",
    "password": "password123",
    "host": "localhost",
    "port": 5432
  }'
```

**Sample Request (Specific table):**
```bash
curl -X POST "http://localhost:8002/schema/extract?domain=ecommerce&table=ecommerce.customers" \
  -H "Content-Type: application/json" \
  -d '{
    "dbname": "olist_ecommerce",
    "user": "postgres", 
    "password": "password123",
    "host": "localhost",
    "port": 5432
  }'
```

**Sample Response:**
```json
[
  {
    "table_name": "ecommerce.customers",
    "table_description": "Customer information including unique identifiers, geographic location data, and customer demographics for the e-commerce platform",
    "columns": [
      {
        "column_name": "customer_id",
        "data_type": "varchar",
        "description": "Unique identifier for each customer in the system"
      },
      {
        "column_name": "customer_unique_id", 
        "data_type": "varchar",
        "description": "Alternative unique identifier for customer tracking"
      },
      {
        "column_name": "customer_zip_code_prefix",
        "data_type": "integer",
        "description": "ZIP code prefix for customer's address location"
      },
      {
        "column_name": "customer_city",
        "data_type": "varchar", 
        "description": "City where the customer is located"
      },
      {
        "column_name": "customer_state",
        "data_type": "varchar",
        "description": "State or province where the customer resides"
      }
    ]
  }
]
```

---

### 3. Generate Table Description

**Endpoint:** `POST /description/generate`  
**Method:** POST  
**Why POST?** This endpoint creates new content (AI-generated descriptions) and modifies server state (caching). The operation is not idempotent as it may generate different descriptions on subsequent calls.

**Description:** Generate a description for a specified table using AI.

**Sample Request:**
```bash
curl -X POST "http://localhost:8002/description/generate" \
  -H "Content-Type: application/json" \
  -d '{
    "table_name": "orders",
    "schema_name": "ecommerce", 
    "domain": "ecommerce"
  }'
```

**Sample Response:**
```json
{
  "table_name": "ecommerce.orders",
  "description": "Order transaction records containing order details, customer information, timestamps, and order status tracking for the e-commerce platform"
}
```

---

### 4. Generate Full Schema with Descriptions

**Endpoint:** `POST /description/generate_full`  
**Method:** POST  
**Why POST?** Combines database querying with AI generation, requires DB credentials in request body, and modifies server state through caching. This is a complex operation that creates new content.

**Description:** Generate complete schema information with AI-generated descriptions for table and all columns.

**Sample Request:**
```bash
curl -X POST "http://localhost:8002/description/generate_full" \
  -H "Content-Type: application/json" \
  -d '{
    "dbname": "olist_ecommerce",
    "user": "postgres",
    "password": "password123", 
    "host": "localhost",
    "port": 5432,
    "table_name": "products",
    "schema_name": "ecommerce",
    "domain": "ecommerce"
  }'
```

**Sample Response:**
```json
{
  "table_name": "ecommerce.products",
  "table_description": "Product catalog containing detailed product information, categories, measurements, and metadata for all items available in the e-commerce platform",
  "columns": [
    {
      "column_name": "product_id",
      "data_type": "varchar",
      "description": "Unique identifier for each product in the catalog"
    },
    {
      "column_name": "product_category_name",
      "data_type": "varchar", 
      "description": "Category classification for the product (e.g., electronics, clothing, home)"
    },
    {
      "column_name": "product_name_length",
      "data_type": "integer",
      "description": "Character length of the product name for metadata analysis"
    },
    {
      "column_name": "product_description_length",
      "data_type": "integer",
      "description": "Character length of the product description text"
    }
  ]
}
```

---

### 5. Update Table and Column Descriptions

**Endpoint:** `POST /description/update`  
**Method:** POST  
**Why POST?** This endpoint modifies database records (updates descriptions) and creates audit logs. While conceptually similar to PUT/PATCH, POST is used because it performs multiple operations (update + audit logging) and is not strictly idempotent due to audit trail creation.

**Description:** Update table and column descriptions in the database.

**Sample Request:**
```bash
curl -X POST "http://localhost:8002/description/update" \
  -H "Content-Type: application/json" \
  -d '{
    "dbname": "olist_ecommerce",
    "user": "postgres",
    "password": "password123",
    "host": "localhost", 
    "port": 5432,
    "schema_name": "ecommerce",
    "table_name": "orders",
    "table_description": "Updated description for orders table containing comprehensive order transaction data",
    "column_descriptions": {
      "order_id": "Primary key identifier for each order transaction",
      "customer_id": "Foreign key reference to the customer who placed the order",
      "order_status": "Current status of the order (delivered, shipped, processing, etc.)"
    }
  }'
```

**Sample Response (Success):**
```json
{
  "status": "success",
  "message": "All descriptions updated for ecommerce.orders"
}
```

**Sample Response (Partial Success):**
```json
{
  "status": "partial_success", 
  "message": "Some descriptions for ecommerce.orders",
  "failed_updates": [
    "Column nonexistent_column: Column does not exist"
  ]
}
```

---

### 6. Process User Query

**Endpoint:** `POST /query/process_user_query`  
**Method:** POST  
**Why POST?** This is a complex processing operation that takes natural language input, performs AI processing, validates queries, and modifies cache state. It's not idempotent and requires a request body with sensitive database credentials.

**Description:** Process a natural language question, validate it, extract relevant tables, and decompose into executable SQL queries.

**Sample Request:**
```bash
curl -X POST "http://localhost:8002/query/process_user_query" \
  -H "Content-Type: application/json" \
  -d '{
    "dbname": "olist_ecommerce",
    "user": "postgres", 
    "password": "password123",
    "host": "localhost",
    "port": 5432,
    "query": "What are the top 5 cities by total order value?",
    "domain": "ecommerce",
    "execute": false
  }'
```

**Sample Response:**
```json
{
  "rephrased_question": "What are the top 5 cities by total order value?",
  "tables": ["ecommerce.orders", "ecommerce.customers", "ecommerce.order_items"],
  "table_info": [
    {
      "table_name": "ecommerce.orders", 
      "table_description": "Order transaction records with customer and timing information",
      "columns": [
        {
          "column_name": "order_id",
          "data_type": "varchar",
          "description": "Unique identifier for each order"
        },
        {
          "column_name": "customer_id",
          "data_type": "varchar", 
          "description": "Foreign key to customer table"
        }
      ]
    }
  ],
  "sub_questions": [],
  "sub_queries": [],
  "final_query": "SELECT c.customer_city, SUM(oi.price) as total_order_value FROM ecommerce.customers c JOIN ecommerce.orders o ON c.customer_id = o.customer_id JOIN ecommerce.order_items oi ON o.order_id = oi.order_id GROUP BY c.customer_city ORDER BY total_order_value DESC LIMIT 5;",
  "processing_time": 2.45
}
```

**Sample Response (Error - Invalid Question):**
```json
{
  "error": "The input appears to be a greeting or out of context for the e-commerce domain. Please provide a relevant question related to the database."
}
```

---

### 7. Execute SQL Query

**Endpoint:** `POST /query/execute`  
**Method:** POST  
**Why POST?** Executes SQL queries against the database, which can potentially modify database state (though currently limited to SELECT). Requires database credentials in request body and is not idempotent (query results may change between calls).

**Description:** Execute a provided SQL query against the database.

**Sample Request:**
```bash
curl -X POST "http://localhost:8002/query/execute" \
  -H "Content-Type: application/json" \
  -d '{
    "db_config": {
      "dbname": "olist_ecommerce",
      "user": "postgres",
      "password": "password123",
      "host": "localhost",
      "port": 5432
    },
    "query": "SELECT customer_city, COUNT(*) as order_count FROM ecommerce.customers c JOIN ecommerce.orders o ON c.customer_id = o.customer_id GROUP BY customer_city ORDER BY order_count DESC LIMIT 3;"
  }'
```

**Sample Response:**
```json
{
  "results": [
    {
      "customer_city": "sao paulo",
      "order_count": 15540
    },
    {
      "customer_city": "rio de janeiro", 
      "order_count": 6882
    },
    {
      "customer_city": "belo horizonte",
      "order_count": 2773
    }
  ]
}
```

---

### 8. Summarize Query Results

**Endpoint:** `POST /query/summarize`  
**Method:** POST  
**Why POST?** Performs AI processing to generate summaries, which creates new content and is not idempotent. Requires complex request body with results data, and the AI may generate different summaries for the same input.

**Description:** Generate a natural language summary of query results using AI.

**Sample Request:**
```bash
curl -X POST "http://localhost:8002/query/summarize" \
  -H "Content-Type: application/json" \
  -d '{
    "results": [
      {
        "customer_city": "sao paulo",
        "order_count": 15540
      },
      {
        "customer_city": "rio de janeiro",
        "order_count": 6882  
      },
      {
        "customer_city": "belo horizonte",
        "order_count": 2773
      }
    ],
    "user_question": "What are the top 3 cities by number of orders?",
    "rephrased_question": "What are the top 3 cities by number of orders?"
  }'
```

**Sample Response:**
```json
{
  "summary": "Based on the order data, the top 3 cities by number of orders are:\n\n1. **São Paulo** leads significantly with 15,540 orders, representing the largest customer base\n2. **Rio de Janeiro** follows with 6,882 orders, about 44% of São Paulo's volume\n3. **Belo Horizonte** ranks third with 2,773 orders\n\nSão Paulo dominates the market with more than double the orders of Rio de Janeiro, indicating it's the primary hub for e-commerce activity. The significant drop-off between the first and second cities suggests a concentrated customer base in Brazil's largest metropolitan area."
}
```

---

### 9. Get Audit Logs

**Endpoint:** `POST /audit/logs`  
**Method:** POST  
**Why POST?** Although this retrieves data (conceptually a GET operation), it requires database credentials in the request body for security. POST is used to avoid exposing sensitive credentials in URL parameters, and it supports pagination parameters in the request body.

**Description:** Retrieve audit logs of schema changes with pagination.

**Sample Request:**
```bash
curl -X POST "http://localhost:8002/audit/logs?limit=5&offset=0" \
  -H "Content-Type: application/json" \
  -d '{
    "dbname": "olist_ecommerce",
    "user": "postgres",
    "password": "password123", 
    "host": "localhost",
    "port": 5432
  }'
```

**Sample Response:**
```json
{
  "logs": [
    {
      "id": 1,
      "table_name": "ecommerce.customers",
      "event_type": "UPDATE_TABLE_DESCRIPTION", 
      "changes": {
        "old_description": null,
        "new_description": "Customer information table with geographic and demographic data"
      },
      "event_date": "2024-01-15T10:30:00Z"
    },
    {
      "id": 2,
      "table_name": "ecommerce.orders",
      "event_type": "UPDATE_COLUMN_DESCRIPTION",
      "changes": {
        "column_name": "order_status",
        "old_description": null, 
        "new_description": "Current processing status of the order"
      },
      "event_date": "2024-01-15T11:45:00Z"
    }
  ],
  "total_count": 25
}
```

---

### 10. Clear Cache

**Endpoint:** `POST /cache/clear`  
**Method:** POST  
**Why POST?** This operation modifies server state by clearing caches. It's not idempotent (subsequent calls after cache is already cleared have different effects) and performs an action rather than retrieving data.

**Description:** Clear all application caches (description, query, schema, and LLM client caches).

**Sample Request:**
```bash
curl -X POST "http://localhost:8002/cache/clear"
```

**Sample Response:**
```json
{
  "status": "success",
  "message": "All caches cleared"
}
```

---

### 11. Get Cache Statistics

**Endpoint:** `GET /cache/stats`  
**Method:** GET  
**Why GET?** This is a pure read operation that retrieves current cache statistics without modifying any state. It's safe, idempotent, and perfect for monitoring dashboards that may poll this endpoint frequently.

**Description:** Retrieve current cache usage statistics.

**Sample Request:**
```bash
curl -X GET "http://localhost:8002/cache/stats"
```

**Sample Response:**
```json
{
  "description_cache_size": 12,
  "query_cache_size": 8,
  "schema_cache_info": {
    "hits": 45,
    "misses": 12,
    "maxsize": 128,
    "currsize": 8
  },
  "llm_client_cache_info": {
    "hits": 23,
    "misses": 5, 
    "maxsize": 128,
    "currsize": 1
  }
}
```

## HTTP Method Decision Framework

When designing APIs, choose HTTP methods based on these criteria:

### Use GET when:
- Reading/retrieving data only
- No request body needed
- Operation is safe (no side effects)
- Operation is idempotent
- Response can be cached
- Parameters can be in URL (not sensitive)

### Use POST when:
- Creating new resources
- Processing data or performing operations
- Request body contains sensitive data (credentials, large payloads)
- Operation has side effects
- Operation is not idempotent
- Need to avoid URL length limitations

### Use PUT when:
- Replacing entire resources
- Idempotent updates
- Client knows the exact resource identifier

### Use PATCH when:
- Partial updates to resources
- Modifying specific fields only

### Use DELETE when:
- Removing resources
- Cleanup operations

## Why This API Uses Mostly POST

This Database Schema Management API primarily uses POST for several reasons:

1. **Security**: Database credentials are passed in request bodies, not URLs
2. **Complex Operations**: Most endpoints perform multiple operations (query + process + cache)
3. **AI Integration**: AI operations are not idempotent and create new content
4. **State Modification**: Many operations modify cache or database state
5. **Large Payloads**: Schema information and query results can be large

The exceptions (GET endpoints) are for simple, read-only operations that don't require credentials or complex processing.

All endpoints may return error responses in the following format:

**Sample Error Response:**
```json
{
  "detail": "Database connection failed"
}
```

**Common HTTP Status Codes:**
- `200`: Success
- `400`: Bad Request (invalid input)
- `422`: Unprocessable Entity (validation errors)
- `500`: Internal Server Error

## Environment Variables

The following environment variables must be set:

- `OPENAI_API_KEY`: OpenAI API key for LLM operations
- `S3_BUCKET_NAME`: S3 bucket for configuration files
- `S3_CONFIG_KEY`: S3 key for config.json
- `S3_TABLE_KEY`: S3 key for table context file
- `DB_SECRETS_ARN`: AWS Secrets Manager ARN for database credentials

## Rate Limiting and Performance

- Schema queries are cached using `@lru_cache` for improved performance
- Description generation results are cached in memory
- Query validation and table extraction results are cached
- Consider the processing time for complex queries with multiple table joins

## Security Notes

- Database credentials should be stored securely (e.g., AWS Secrets Manager)
- SQL injection protection is implemented through query validation
- Dangerous SQL operations (DROP, DELETE, etc.) are blocked
- Only SELECT queries are allowed for execution