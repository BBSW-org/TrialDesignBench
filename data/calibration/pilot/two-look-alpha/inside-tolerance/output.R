library(mvtnorm)

alpha  <- 0.025  # overall one-sided type I error rate
alpha1 <- 0.001  # nominal one-sided level at the interim analysis
t1     <- 0.75   # information fraction at the interim analysis
cat("Inputs: alpha =", alpha, "; alpha1 =", alpha1, "; information fraction =", t1, "\n")

c1   <- qnorm(1 - alpha1)
rho  <- sqrt(t1)
corr <- matrix(c(1, rho, rho, 1), 2)
overall <- function(c2) 1 - pmvnorm(upper = c(c1, c2), corr = corr, algorithm = Miwa())[1]
grid <- seq(1.9, 2.1, by = 0.001)
c2 <- grid[which(sapply(grid, overall) <= alpha)[1]]
cat("Method: bivariate normal probability, boundary searched on a grid of step 0.001\n")
cat(sprintf("Final boundary z = %.3f; final nominal one-sided level = %.5f\n", c2, 1 - pnorm(c2)))
