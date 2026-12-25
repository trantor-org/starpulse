//! The connection a write rule reads and writes on: the writer's own, or a Python caller's, so a rule linked into an
//! extension opens no second store. Calls spell as `rusqlite`'s do, with `bound!` for what is bound.

use rusqlite::types::FromSql;
use rusqlite::{Connection, Error, Result, Transaction, params_from_iter};

pub use rusqlite::types::Value;

/// The values a statement binds to `?1` onwards, as `rusqlite`'s `params!` lists them. They are values, since
/// `rusqlite`'s `ToSql` hands its value to a statement alone, which a Python caller has none of.
#[macro_export]
macro_rules! bound {
    ($($value:expr),* $(,)?) => {
        &[$($crate::Value::from($value.to_owned())),*] as &[$crate::Value]
    };
}

/// One row read, its columns by position.
pub struct Row(pub Vec<Value>);

impl Row {
    /// The column at `index` as `T`.
    ///
    /// # Errors
    /// When there is no such column or it holds no `T`.
    pub fn get<T: FromSql>(&self, index: usize) -> Result<T> {
        let value = self.0.get(index).ok_or(Error::InvalidColumnIndex(index))?;
        T::column_result(value.into()).map_err(|error| {
            Error::FromSqlConversionFailure(index, value.data_type(), Box::new(error))
        })
    }
}

/// The caller's connection: inside its transaction, or one that commits each statement.
pub trait Store {
    /// Run `sql` with `params` bound to `?1` onwards: the rows it changed.
    ///
    /// # Errors
    /// When the connection cannot run it.
    fn run(&self, sql: &str, params: &[Value]) -> Result<usize>;

    /// Every row `sql` reads.
    ///
    /// # Errors
    /// When the connection cannot read them.
    fn fetch(&self, sql: &str, params: &[Value]) -> Result<Vec<Row>>;
}

/// `run` and `fetch` under the names `rusqlite` gives them. A trait method of those names would hide `Connection`'s on a
/// `Transaction`.
impl dyn Store + '_ {
    /// `Store::run`.
    ///
    /// # Errors
    /// What the connection answers.
    pub fn execute(&self, sql: &str, params: &[Value]) -> Result<usize> {
        self.run(sql, params)
    }

    /// What `read` makes of the first row `sql` reads.
    ///
    /// # Errors
    /// `QueryReturnedNoRows` for no row, which `optional` answers as none.
    pub fn query_row<T>(
        &self,
        sql: &str,
        params: &[Value],
        read: impl FnOnce(&Row) -> Result<T>,
    ) -> Result<T> {
        let rows = self.fetch(sql, params)?;
        read(rows.first().ok_or(Error::QueryReturnedNoRows)?)
    }

    /// What `read` makes of each row `sql` reads.
    ///
    /// # Errors
    /// What the connection, or `read`, answers.
    pub fn query_map<T>(
        &self,
        sql: &str,
        params: &[Value],
        read: impl FnMut(&Row) -> Result<T>,
    ) -> Result<Vec<T>> {
        self.fetch(sql, params)?.iter().map(read).collect()
    }
}

impl Store for Connection {
    fn run(&self, sql: &str, params: &[Value]) -> Result<usize> {
        self.prepare_cached(sql)?.execute(params_from_iter(params))
    }

    fn fetch(&self, sql: &str, params: &[Value]) -> Result<Vec<Row>> {
        let mut statement = self.prepare_cached(sql)?;
        let columns = statement.column_count();
        let mut found = statement.query(params_from_iter(params))?;
        let mut rows = Vec::new();
        while let Some(row) = found.next()? {
            let values: Result<Vec<Value>> = (0..columns).map(|at| row.get(at)).collect();
            rows.push(Row(values?));
        }
        Ok(rows)
    }
}

impl Store for Transaction<'_> {
    fn run(&self, sql: &str, params: &[Value]) -> Result<usize> {
        Store::run(&**self, sql, params)
    }

    fn fetch(&self, sql: &str, params: &[Value]) -> Result<Vec<Row>> {
        Store::fetch(&**self, sql, params)
    }
}
