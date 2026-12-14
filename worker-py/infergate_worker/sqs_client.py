import json
import os
from typing import Any, Dict, List, Optional, Tuple

import boto3
from botocore.config import Config

from infergate_worker.config import Settings


class SqsHelper:
    def __init__(self, settings: Settings):
        self.settings = settings
        kwargs: Dict[str, Any] = {
            "region_name": settings.aws_region,
            "config": Config(retries={"max_attempts": 3, "mode": "standard"}),
        }
        if settings.sqs_endpoint_url:
            kwargs["endpoint_url"] = settings.sqs_endpoint_url
            kwargs["aws_access_key_id"] = os.getenv("AWS_ACCESS_KEY_ID", "test")
            kwargs["aws_secret_access_key"] = os.getenv("AWS_SECRET_ACCESS_KEY", "test")
        self.client = boto3.client("sqs", **kwargs)
        self._queue_url: Optional[str] = None
        self._dlq_url: Optional[str] = None

    def _get_or_create_queue(self, name: str, attributes: Optional[Dict[str, str]] = None) -> str:
        try:
            return self.client.get_queue_url(QueueName=name)["QueueUrl"]
        except self.client.exceptions.QueueDoesNotExist:
            kwargs: Dict[str, Any] = {"QueueName": name}
            if attributes:
                kwargs["Attributes"] = attributes
            return self.client.create_queue(**kwargs)["QueueUrl"]

    def ensure_queues(self) -> Tuple[str, str]:
        if self._queue_url and self._dlq_url:
            return self._queue_url, self._dlq_url

        self._dlq_url = self._get_or_create_queue(self.settings.sqs_dlq_name)

        dlq_attrs = self.client.get_queue_attributes(
            QueueUrl=self._dlq_url, AttributeNames=["QueueArn"]
        )
        dlq_arn = dlq_attrs["Attributes"]["QueueArn"]

        redrive_policy = json.dumps({"deadLetterTargetArn": dlq_arn, "maxReceiveCount": "5"})
        self._queue_url = self._get_or_create_queue(
            self.settings.sqs_queue_name,
            attributes={
                "VisibilityTimeout": str(self.settings.visibility_timeout_sec),
                "RedrivePolicy": redrive_policy,
            },
        )
        return self._queue_url, self._dlq_url

    def send_job(self, body: Dict[str, Any], traceparent: str = "") -> str:
        queue_url, _ = self.ensure_queues()
        attrs = {}
        if traceparent:
            attrs["traceparent"] = {"DataType": "String", "StringValue": traceparent}
        resp = self.client.send_message(
            QueueUrl=queue_url,
            MessageBody=json.dumps(body),
            MessageAttributes=attrs,
        )
        return resp["MessageId"]

    def send_to_dlq(self, body: Dict[str, Any], traceparent: str = "", error: str = "") -> str:
        _, dlq_url = self.ensure_queues()
        attrs = {}
        if traceparent:
            attrs["traceparent"] = {"DataType": "String", "StringValue": traceparent}
        if error:
            attrs["error"] = {"DataType": "String", "StringValue": error[:256]}
        resp = self.client.send_message(
            QueueUrl=dlq_url,
            MessageBody=json.dumps(body),
            MessageAttributes=attrs,
        )
        return resp["MessageId"]

    def receive_messages(self, max_messages: int = 5, wait_time_sec: int = 2) -> List[Dict[str, Any]]:
        queue_url, _ = self.ensure_queues()
        resp = self.client.receive_message(
            QueueUrl=queue_url,
            MaxNumberOfMessages=max_messages,
            WaitTimeSeconds=wait_time_sec,
            MessageAttributeNames=["All"],
        )
        return resp.get("Messages", [])

    def delete_message(self, receipt_handle: str) -> None:
        queue_url, _ = self.ensure_queues()
        self.client.delete_message(QueueUrl=queue_url, ReceiptHandle=receipt_handle)

    def receive_dlq_messages(self, max_messages: int = 10) -> List[Dict[str, Any]]:
        _, dlq_url = self.ensure_queues()
        resp = self.client.receive_message(
            QueueUrl=dlq_url,
            MaxNumberOfMessages=max_messages,
            WaitTimeSeconds=1,
            MessageAttributeNames=["All"],
        )
        return resp.get("Messages", [])

    def delete_dlq_message(self, receipt_handle: str) -> None:
        _, dlq_url = self.ensure_queues()
        self.client.delete_message(QueueUrl=dlq_url, ReceiptHandle=receipt_handle)
