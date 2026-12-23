use crate::{Observation, Xray};
use bytes::Bytes;
use futures_util::{Stream, StreamExt};
use reqwest::{Client, Request};
use serde::de::DeserializeOwned;

pub struct Response {
    inner: reqwest::Response,
    observation: Option<Observation>,
    buffer: Option<Vec<u8>>,
    cap: usize,
    reading: bool,
}
impl std::ops::Deref for Response {
    type Target = reqwest::Response;
    fn deref(&self) -> &Self::Target {
        &self.inner
    }
}

impl Xray {
    pub async fn execute(
        &self,
        client: &Client,
        request: Request,
        chain: &str,
    ) -> Result<Response, reqwest::Error> {
        let observation = if request.method() == reqwest::Method::POST {
            request
                .body()
                .and_then(|body| body.as_bytes())
                .and_then(|body| self.start(request.url().as_str(), chain, body))
        } else {
            None
        };
        if observation.is_some() {
            self.track(&request, chain);
        }
        let mut pending = crate::Pending {
            observation,
            status: 0,
        };
        match client.execute(request).await {
            Ok(inner) => {
                let cap = self.options.max_body_bytes;
                let inspect = inspect_body(&inner, cap);
                let response = Response {
                    inner,
                    observation: pending.observation.take(),
                    buffer: inspect.then(Vec::new),
                    cap,
                    reading: false,
                };
                Ok(response)
            }
            Err(error) => {
                if let Some(observation) = pending.observation.take() {
                    observation.finish(0, None, Some(failure_kind(&error)));
                }
                Err(error)
            }
        }
    }
}

pub(crate) fn inspect_body(response: &reqwest::Response, cap: usize) -> bool {
    decoded(response.headers()) && response.content_length().is_none_or(|n| n <= cap as u64)
}

fn failure_kind(error: &reqwest::Error) -> &'static str {
    if error.is_timeout() {
        "timeout"
    } else {
        "network"
    }
}
impl Response {
    fn finish(&mut self, body: Option<&[u8]>, failure: Option<&str>) {
        if let Some(observation) = self.observation.take() {
            observation.finish(self.inner.status().as_u16(), body, failure);
        }
    }
    pub async fn chunk(&mut self) -> Result<Option<Bytes>, reqwest::Error> {
        self.reading = true;
        let chunk = self.inner.chunk().await;
        self.reading = false;
        match chunk {
            Ok(Some(chunk)) => {
                if let Some(buffer) = self.buffer.as_mut() {
                    if chunk.len() > self.cap - buffer.len() {
                        self.buffer = None;
                    } else {
                        buffer.extend_from_slice(&chunk);
                    }
                }
                Ok(Some(chunk))
            }
            Ok(None) => {
                if let Some(observation) = self.observation.take() {
                    observation.finish(self.inner.status().as_u16(), self.buffer.as_deref(), None);
                }
                Ok(None)
            }
            Err(error) => {
                self.finish(None, Some(failure_kind(&error)));
                Err(error)
            }
        }
    }
    pub async fn bytes(mut self) -> Result<Bytes, reqwest::Error> {
        let mut bytes = Vec::new();
        while let Some(chunk) = self.chunk().await? {
            bytes.extend_from_slice(&chunk);
        }
        Ok(Bytes::from(bytes))
    }
    pub async fn json<T: DeserializeOwned>(
        self,
    ) -> Result<T, Box<dyn std::error::Error + Send + Sync>> {
        Ok(serde_json::from_slice(&self.bytes().await?)?)
    }
    pub fn bytes_stream(self) -> impl Stream<Item = Result<Bytes, reqwest::Error>> {
        futures_util::stream::unfold(Some(self), |state| async move {
            let mut response = state?;
            match response.chunk().await {
                Ok(Some(chunk)) => Some((Ok(chunk), Some(response))),
                Ok(None) => None,
                Err(error) => Some((Err(error), None)),
            }
        })
        .boxed()
    }
}
impl Drop for Response {
    fn drop(&mut self) {
        self.finish(None, self.reading.then_some("cancelled"));
    }
}

fn decoded(headers: &reqwest::header::HeaderMap) -> bool {
    headers
        .get_all(reqwest::header::CONTENT_ENCODING)
        .iter()
        .all(|value| {
            value.to_str().is_ok_and(|text| {
                text.split(',')
                    .all(|coding| coding.trim().eq_ignore_ascii_case("identity"))
            })
        })
}

#[cfg(test)]
mod tests {
    use super::*;
    use reqwest::header::{HeaderMap, CONTENT_ENCODING};

    #[test]
    fn checks_every_encoding_field() {
        let mut headers = HeaderMap::new();
        assert!(decoded(&headers));
        headers.append(CONTENT_ENCODING, "Identity, identity".parse().unwrap());
        assert!(decoded(&headers));
        headers.append(CONTENT_ENCODING, "gzip".parse().unwrap());
        assert!(!decoded(&headers));
    }
}
