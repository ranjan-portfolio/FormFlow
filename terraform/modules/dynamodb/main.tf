locals {
  # The same indexes as INDEXES in src/formflow/dynamo.py. Change both together.
  listed = ["confidence", "reasons", "requestType", "workitemId", "review"]
  indexes = {
    by_kind    = { hash = "kind", range = "receivedAt", include = concat(local.listed, ["status"]) }
    by_status  = { hash = "status", range = "receivedAt", include = local.listed }
    to_forward = { hash = "queue", range = "queueAt", include = [] }
  }
}

resource "aws_dynamodb_table" "decisions" {
  name                        = var.name
  billing_mode                = "PAY_PER_REQUEST"
  hash_key                    = "id"
  deletion_protection_enabled = var.deletion_protection

  dynamic "attribute" {
    for_each = toset(["id", "kind", "status", "queue", "receivedAt", "queueAt"])

    content {
      name = attribute.value
      type = "S"
    }
  }

  dynamic "global_secondary_index" {
    for_each = local.indexes

    content {
      name               = global_secondary_index.key
      projection_type    = length(global_secondary_index.value.include) > 0 ? "INCLUDE" : "KEYS_ONLY"
      non_key_attributes = length(global_secondary_index.value.include) > 0 ? global_secondary_index.value.include : null

      key_schema {
        attribute_name = global_secondary_index.value.hash
        key_type       = "HASH"
      }

      key_schema {
        attribute_name = global_secondary_index.value.range
        key_type       = "RANGE"
      }
    }
  }

  # Restore to any second of the last 35 days.
  point_in_time_recovery {
    enabled = true
  }
}

# Stands in for the real workitem system. The app expects exactly this name.
resource "aws_dynamodb_table" "mock_workitems" {
  name                        = "internal_mock"
  billing_mode                = "PAY_PER_REQUEST"
  hash_key                    = "id"
  deletion_protection_enabled = var.deletion_protection

  attribute {
    name = "id"
    type = "S"
  }

  point_in_time_recovery {
    enabled = true
  }
}
