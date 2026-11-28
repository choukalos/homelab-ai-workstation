# Quality Test: Code Generation
## Prompt
Write a bash script that parses docker container logs...

## Output

```bash
<think>

</think>

```bash
#!/bin/bash

# Parse docker container logs from stdin, identify ERROR and FATAL messages,
# extract timestamp and container name if present, and output a summary CSV.
# Handles multi-line log formats gracefully.

set -euo pipefail

# Output CSV header
echo "timestamp,container,severity,message"

# Variables to track current log entry
current_timestamp=""
current_container=""
current_severity=""
current_message=""
in_entry=0

# Function to flush the current entry if it's an ERROR or FATAL
flush_entry() {
    if [[ $in_entry -eq 1 ]]; then
        # Only output if severity is ERROR or FATAL
        if [[ "$current_severity" == "ERROR" || "$current_severity" == "FATAL" ]]; then
            # Escape CSV fields: wrap in quotes, escape internal quotes by doubling
            local ts="${current_timestamp//\"/\"\"}"
            local cont="${current_container//\"/\"\"}"
            local sev="${current_severity//\"/\"\"}"
            local msg="${current_message//\"/\"\"}"
            # Replace newlines in message with spaces for CSV compatibility
            msg="${msg//$'\n'/ }"
            msg="${msg//$'\r'/ }"
            echo "\"${ts}\",\"${cont}\",\"${sev}\",\"${msg}\""
        fi
    fi
    # Reset variables
    current_timestamp=""
    current_container=""
    current_severity=""
    current_message=""
    in_entry=0
}

# Read lines from stdin
while IFS= read -r line || [[ -n "$line" ]]; do
    # Check if this line starts a new log entry (contains a timestamp pattern)
    # Common timestamp patterns: ISO 8601, docker format, etc.
    # Try to match: YYYY-MM-DDTHH:MM:SS, YYYY-MM-DD HH:MM:SS, etc.
    
    # Pattern for ISO 8601 timestamp: 2024-01-15T10:30:45.123Z or 2024-01-15 10:30:45
    if [[ "$line" =~ ^([0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?(Z|[+-][0-9]{2}:?[0-9]{2})?) ]]; then
        # Flush previous entry
        flush_entry
        
        # Extract timestamp
        current_timestamp="${BASH_REMATCH[1]}"
        
        # Try to extract container name - look for common patterns
        # Docker logs often have format: container_name | message
        # Or: [container_name] message
        # Or: container_name: message
        current_container=""
        if [[ "$line" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?(Z|[+-][0-9]{2}:?[0-9]{2})?[[:space:]]+([a-zA-Z0-9._-]+)[[:space:]]*\| ]]; then
            current_container="${BASH_REMATCH[3]}"
        elif [[ "$line" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?(Z|[+-][0-9]{2}:?[0-9]{2})?[[:space:]]+\[([a-zA-Z0-9._-]+)\] ]]; then
            current_container="${BASH_REMATCH[3]}"
        elif [[ "$line" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?(Z|[+-][0-9]{2}:?[0-9]{2})?[[:space:]]+([a-zA-Z0-9._-]+): ]]; then
            current_container="${BASH_REMATCH[3]}"
        fi
        
        # Try to extract severity - look for ERROR, FATAL, WARN, INFO, DEBUG, TRACE
        current_severity=""
        if [[ "$line" =~ [[:space:]](FATAL)[[:space:]] ]]; then
            current_severity="FATAL"
        elif [[ "$line" =~ [[:space:]](ERROR)[[:space:]] ]]; then
            current_severity="ERROR"
        elif [[ "$line" =~ [[:space:]](WARN)[[:space:]] ]]; then
            current_severity="WARN"
        elif [[ "$line" =~ [[:space:]](INFO)[[:space:]] ]]; then
            current_severity="INFO"
        elif [[ "$line" =~ [[:space:]](DEBUG)[[:space:]] ]]; then
            current_severity="DEBUG"
        elif [[ "$line" =~ [[:space:]](TRACE)[[:space:]] ]]; then
            current_severity="TRACE"
        fi
        
        # Extract message - everything after the severity keyword, or after container/timestamp
        # Find the position after severity if present
        msg_part="$line"
        if [[ -n "$current_severity" ]]; then
            # Remove timestamp, container, and severity from the beginning
            # This is a simplified approach - extract everything after the severity keyword
            if [[ "$line" =~ ^.*[[:space:]]${current_severity}[[:space:]]+(.*)$ ]]; then
                current_message="${BASH_REMATCH[1]}"
            else
                current_message="$line"
            fi
        else
            current_message="$line"
        fi
        
        in_entry=1
        
    elif [[ $in_entry -eq 1 ]]; then
        # This is a continuation line (multi-line log entry)
        # Append to current message
        if [[ -n "$current_message" ]]; then
            current_message="${current_message} ${line}"
        else
            current_message="$line"
        fi
    fi
done

# Flush the last entry
flush_entry
```
```
