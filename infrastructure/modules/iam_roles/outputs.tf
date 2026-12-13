output "role_arns" {
  description = "Map of IAM role ARNs keyed by role name. Consuming phases reference entries as module.iam_roles.role_arns[\"db_migrator\"] etc."
  value = {
    db_migrator                   = aws_iam_role.db_migrator.arn
    cognito_trigger               = aws_iam_role.cognito_trigger.arn
    aurora_reader                 = aws_iam_role.aurora_reader.arn
    aurora_writer                 = aws_iam_role.aurora_writer.arn
    blocks_writer                 = aws_iam_role.blocks_writer.arn
    friends_writer                = aws_iam_role.friends_writer.arn
    dynamodb_chat_writer          = aws_iam_role.dynamodb_chat_writer.arn
    dynamodb_notifications_writer = aws_iam_role.dynamodb_notifications_writer.arn
    stepfn_task                   = aws_iam_role.stepfn_task.arn
    aurora_reader_match           = aws_iam_role.aurora_reader_match.arn
    aurora_refresh_lambda         = aws_iam_role.aurora_refresh_lambda.arn
    chat_resolver                 = aws_iam_role.chat_resolver.arn
    # Story 8.1 — AppSync IAM roles
    appsync_logs                 = aws_iam_role.appsync_logs.arn
    appsync_chat_resolver_invoke = aws_iam_role.appsync_chat_resolver_invoke.arn
    # Story 8.9a — room_state_publisher IAM role
    room_state_publisher = aws_iam_role.room_state_publisher.arn
    # Story 8.9c — notifications_publisher IAM role
    notifications_publisher = aws_iam_role.notifications_publisher.arn
    # Story 8.10 — push_fanout IAM role
    push_fanout = aws_iam_role.push_fanout.arn
    # Story 8.11 — push_tokens IAM role
    push_tokens = aws_iam_role.push_tokens.arn
    # Story 8.12 — stale_token_cleanup IAM role
    stale_token_cleanup = aws_iam_role.stale_token_cleanup.arn
    # Story 9.1 — stepfn_deletion_exec IAM role (Step Functions execution role)
    stepfn_deletion_exec = aws_iam_role.stepfn_deletion_exec.arn
    # Story 9.8 — write_audit_log IAM role (DynamoDB PutItem on account_deletion_audit)
    write_audit_log = aws_iam_role.write_audit_log.arn
    # Story 9.3 — cognito_user_state IAM role (AdminDisableUser/AdminDeleteUser/AdminGetUser)
    cognito_user_state = aws_iam_role.cognito_user_state.arn
    # Phase 16 F1.3 — cognito_pre_sign_up IAM role (ListUsers/AdminLinkProviderForUser/AdminDeleteUser)
    cognito_pre_sign_up = aws_iam_role.cognito_pre_sign_up.arn
    # Story 9.4 — deactivate_chat_rooms IAM role (DynamoDB Query/UpdateItem/BatchWriteItem)
    deactivate_chat_rooms = aws_iam_role.deactivate_chat_rooms.arn
    # Story 9.6 — anonymize_chat_messages IAM role (DynamoDB Query/UpdateItem on ChatMessages)
    anonymize_chat_messages = aws_iam_role.anonymize_chat_messages.arn
    # Story 9.7 — delete_dynamodb_personal_data IAM role (DynamoDB Query/BatchWriteItem on Notifications + PushNotificationTokens)
    delete_dynamodb_personal_data = aws_iam_role.delete_dynamodb_personal_data.arn
    # Story 9.2 — validate_deletion_request IAM role (DynamoDB Query/PutItem on account_deletion_audit only)
    validate_deletion_request = aws_iam_role.validate_deletion_request.arn
    # Story 9.9 — deletion_initiator IAM role (states:StartExecution + states:DescribeExecution)
    deletion_initiator = aws_iam_role.deletion_initiator.arn
    # Story 9.12 — hard_delete_user_chat_messages IAM role (DynamoDB Query/DeleteItem on ChatMessages)
    hard_delete_user_chat_messages = aws_iam_role.hard_delete_user_chat_messages.arn
    # Story 15.F1.5 — uploads_writer IAM role (S3 PutObject presign + DB sex lookup)
    uploads_writer = aws_iam_role.uploads_writer.arn
    # Story 16.F2.3 — photos_writer IAM role (photo gallery API + background processing)
    photos_writer = aws_iam_role.photos_writer.arn
    # Story 16.F5.1 — news_ingest IAM role (DynamoDB Query + PutItem on NewsArticles)
    news_ingest = aws_iam_role.news_ingest.arn

    # Story 16.F5.2 — news_reader IAM role (DynamoDB Query on NewsArticles only)
    news_reader = aws_iam_role.news_reader.arn
    # Story 16.F6.2 - reels_reader IAM role (DynamoDB Query on Reels only)
    reels_reader = aws_iam_role.reels_reader.arn
    # Story 16.F6.1 - reels_ingest IAM role (Reels + ReelChannels tables, YouTube key secret)
    reels_ingest = aws_iam_role.reels_ingest.arn
    # Story 16.F7.1 — delete_user_files IAM role (S3 list + delete versions on both photo buckets and the document bucket)
    delete_user_files = aws_iam_role.delete_user_files.arn
    # Story 16.F7.1 — orphan_photo_sweep IAM role (user_photos read, S3 list + delete versions on the two photo buckets)
    orphan_photo_sweep = aws_iam_role.orphan_photo_sweep.arn
    # Story 15.F2.2 — notifications_reader IAM role (DynamoDB Query + UpdateItem on Notifications)
    notifications_reader = aws_iam_role.notifications_reader.arn
    # Story 15.F4.3 — can_request_reader IAM role (Postgres read-only via app_user credential)
    can_request_reader = aws_iam_role.can_request_reader.arn
  }
}
